import { useCallback, useEffect, useRef, useState } from "react";
import type { Locale } from "../i18n/locales";
import type { Messages } from "../i18n/types";
import { Talk, TalkError, type TalkFailure } from "../talk";
import type { CallMode, ClientMsg, Line, ServerMsg, Summary } from "../types";
import { useSocket } from "../ws";

/** How long to wait for the summary before saying it did not arrive. */
const SUMMARY_WAIT_MS = 3000;

/** `?mode=talk`: the phone is the microphone and the speaker (D-004). */
const TALK_REQUESTED = new URLSearchParams(location.search).get("mode") === "talk";

export type CaptureState = "idle" | "starting" | "ready" | "error" | TalkFailure;

export type CallNotice = keyof Messages["notices"];

/** Server error codes that deserve their own sentence. */
const ERROR_NOTICES: Record<string, CallNotice> = {
  too_many_replies: "replyBusy",
  no_cloned_voice: "noClone",
};

const newReplyId = () => `${Date.now()}-${Math.random().toString(36).slice(2)}`;

const isWaiting = (line: Line) => line.state === "waiting";

/** Sets the state of the line at `index`, if there is one. */
function mark(lines: Line[], index: number, state: Line["state"]): Line[] {
  return lines.map((line, i) => (i === index ? { ...line, state } : line));
}

/**
 * One live call: what was said, what the server and microphone are doing, and
 * what the user can do about it. The screen in `App.tsx` only draws this.
 */
export function useCall(getTicket: (() => Promise<string>) | null, locale: Locale) {
  const [lines, setLines] = useState<Line[]>([]);
  const [state, setState] = useState<string>("idle");
  const [mic, setMic] = useState<boolean | null>(null);
  const [draft, setDraft] = useState("");
  const [summary, setSummary] = useState<Summary | null>(null);
  const [ended, setEnded] = useState(false);
  const [summaryMissing, setSummaryMissing] = useState(false);
  const [missed, setMissed] = useState(false);
  const [phoneLine, setPhoneLine] = useState(false);
  const [clonedVoice, setClonedVoice] = useState(false);
  const [voiceAvailable, setVoiceAvailable] = useState(false);
  const [notice, setNotice] = useState<CallNotice | null>(null);
  const [mode, setMode] = useState<CallMode>(TALK_REQUESTED ? "talk" : "server");
  const [capture, setCapture] = useState<CaptureState>("idle");
  const [paused, setPaused] = useState(false);
  /** This page's microphone is closed while a reply plays on this device. */
  const [replying, setReplying] = useState(false);
  const [carrier, setCarrier] = useState<{ from?: string } | null>(null);
  const [suggestions, setSuggestions] = useState<{ chips: string[]; lang: string | null } | null>(
    null,
  );
  const [greeted, setGreeted] = useState(false);

  const talk = useRef<Talk | null>(null);
  /** Rises whenever the microphone is released, so a slow start can notice. */
  const captureRun = useRef(0);
  const speaking = useRef(false);
  const sendRef = useRef<(message: ClientMsg) => boolean>(() => false);
  const callerLang = useRef<string | null>(null);
  const summaryTimer = useRef<number | null>(null);
  const connectedBefore = useRef(false);
  const lastId = useRef(0);

  const newLine = useCallback((line: Omit<Line, "id">): Line => {
    lastId.current += 1;
    return { id: lastId.current, ...line };
  }, []);

  const clearSummaryTimer = useCallback(() => {
    if (summaryTimer.current !== null) {
      window.clearTimeout(summaryTimer.current);
      summaryTimer.current = null;
    }
  }, []);
  useEffect(() => clearSummaryTimer, [clearSummaryTimer]);

  const releaseMicrophone = useCallback((next: CaptureState) => {
    captureRun.current += 1;
    talk.current?.stop();
    talk.current = null;
    setPaused(false);
    setReplying(false);
    setCapture(next);
  }, []);

  // Leaving the page must release the microphone, not just the socket.
  useEffect(
    () => () => {
      captureRun.current += 1;
      talk.current?.stop();
      talk.current = null;
    },
    [],
  );

  /** Half-duplex, page side: our own reply must not be captured. */
  const holdMicrophone = useCallback((hold: boolean) => {
    talk.current?.setMuted(hold);
    setReplying(hold && talk.current !== null);
  }, []);

  const onMsg = useCallback(
    (msg: ServerMsg) => {
      switch (msg.type) {
        case "hello":
          setMic(msg.mic);
          if (msg.mode) setMode(msg.mode);
          if (typeof msg.phone_line === "boolean") setPhoneLine(msg.phone_line);
          if (typeof msg.cloned_voice === "boolean") setClonedVoice(msg.cloned_voice);
          setVoiceAvailable(msg.cloned_voice_available ?? false);
          setNotice(null);
          setCarrier(null);
          setGreeted(true);
          if (connectedBefore.current) {
            // The server has forgotten the last connection, and so cannot say
            // what happened to replies that were still waiting.
            const gap = newLine({ who: "gap", text: "" });
            setLines((prev) => {
              if (prev.length === 0) return prev;
              const settled = prev.map((line) =>
                isWaiting(line) ? { ...line, state: "unsure" as const } : line,
              );
              return prev[prev.length - 1].who === "gap" ? settled : [...settled, gap];
            });
          }
          connectedBefore.current = true;
          // The microphone is still open here, so ask the server to listen again.
          if (talk.current) sendRef.current({ type: "start_capture" });
          break;
        case "phone_line":
          setPhoneLine(msg.enabled);
          break;
        case "cloned_voice":
          setClonedVoice(msg.enabled);
          break;
        case "status":
          setState(msg.state);
          speaking.current = msg.state === "speaking";
          // The player's drain re-opens the microphone when the audio has played.
          if (msg.state === "speaking") holdMicrophone(true);
          if (msg.state === "listening" && !talk.current?.playing) holdMicrophone(false);
          break;
        case "audio":
          if (msg.final) break;
          try {
            talk.current?.play(msg.data, msg.rate);
          } catch {
            setNotice("playback");
          }
          break;
        case "carrier":
          // A real inbound call is the audio source; the local mic is idle.
          setCarrier(msg.state === "live" ? { from: msg.from } : null);
          break;
        case "capture":
          // `stopped` is the server closing the call: release the phone's
          // microphone, not just the socket.
          if (msg.state === "stopped") releaseMicrophone("idle");
          else if (msg.state === "error") releaseMicrophone("error");
          else if (talk.current) setCapture("ready");
          break;
        case "stt":
          setNotice(
            msg.state === "ready"
              ? null
              : msg.state === "failed"
                ? "speechFailed"
                : "speechLost",
          );
          break;
        case "transcript": {
          setMissed(false);
          // A new caller language makes the previous suggestions the wrong script.
          if (msg.lang !== callerLang.current) setSuggestions(null);
          callerLang.current = msg.lang;
          const { text, lang, latency_ms } = msg;
          const line = newLine({ who: "caller", text, lang, latency_ms });
          setLines((prev) => [...prev, line]);
          break;
        }
        case "suggest":
          // Replies in the caller's language, the direct answer first. Until
          // they arrive, or if the model fails, the built-in ones stay.
          setSuggestions({ chips: msg.chips, lang: msg.lang });
          break;
        case "speak": {
          // The tap already put this line on screen; `speak` comes seconds later,
          // when it has been synthesised and sent. Replies are spoken in order.
          const spoken = newLine({ who: "me", text: msg.text });
          setLines((prev) => {
            const index = prev.findIndex((line) => isWaiting(line) && line.text === msg.text);
            return index < 0 ? [...prev, spoken] : mark(prev, index, undefined);
          });
          break;
        }
        case "retry":
          setMissed(true);
          break;
        case "summary":
          clearSummaryTimer();
          setSummary({
            who: msg.who,
            agreed: msg.agreed,
            next: msg.next,
            turns: msg.turns,
            duration_s: msg.duration_s,
          });
          setSummaryMissing(false);
          setMissed(false);
          setEnded(true);
          setState("idle");
          break;
        case "error": {
          if (msg.code === "no_cloned_voice") setClonedVoice(false);
          // The oldest waiting reply is being spoken; the newest is the one refused.
          if (msg.code === "tts_failed") {
            setLines((prev) => mark(prev, prev.findIndex(isWaiting), "failed"));
            break; // the line itself says so, with a way to try again
          }
          if (msg.code === "too_many_replies")
            setLines((prev) => mark(prev, prev.map(isWaiting).lastIndexOf(true), "failed"));
          const known = ERROR_NOTICES[msg.code ?? ""];
          setNotice(known ?? null);
          if (!known) setState("error");
          break;
        }
      }
    },
    [clearSummaryTimer, holdMicrophone, newLine, releaseMicrophone],
  );

  const {
    state: socket,
    reconnect,
    send,
    sendBytes,
  } = useSocket(onMsg, TALK_REQUESTED ? "?mode=talk" : "", getTicket);
  sendRef.current = send;

  const startListening = async () => {
    if (capture === "starting" || capture === "ready") return;
    if (!window.isSecureContext) {
      setCapture("insecure");
      return;
    }
    setCapture("starting");
    captureRun.current += 1;
    const run = captureRun.current;
    try {
      const engine = await Talk.start({
        onFrame: (frame) => sendBytes(frame),
        // A gap inside a reply also drains the player; the server says when
        // the reply is over.
        onPlaybackDrained: () => {
          if (!speaking.current) holdMicrophone(false);
        },
        onMicrophoneLost: () => releaseMicrophone("noDevice"),
      });
      if (run !== captureRun.current) {
        engine.stop(); // the call ended while the permission prompt was open
        return;
      }
      talk.current = engine;
      // Offline, the next `hello` asks again.
      send({ type: "start_capture" });
    } catch (err) {
      if (run === captureRun.current) setCapture(err instanceof TalkError ? err.kind : "error");
    }
  };

  const togglePause = () => {
    talk.current?.setPaused(!paused);
    setPaused(!paused);
  };

  /** Shown at once: waiting for the audio would look as if the tap did nothing. */
  const say = (text: string): boolean => {
    if (!send({ type: "reply", text, id: newReplyId() })) {
      setNotice("notSent");
      return false;
    }
    setNotice(null);
    const line = newLine({ who: "me", text, state: "waiting" });
    setLines((prev) => [...prev, line]);
    return true;
  };

  const sendDraft = () => {
    const text = draft.trim();
    if (text && say(text)) setDraft("");
  };

  /** A suggestion leaves an unfinished draft alone, unless it needs the box itself. */
  const sendReply = (text: string) => {
    if (!say(text) && !draft.trim()) setDraft(text);
  };

  const sayAgain = (line: Line) => {
    if (say(line.text)) setLines((prev) => prev.filter((other) => other.id !== line.id));
  };

  const endCall = () => {
    if (ended) return;
    // End it here too: the phone's microphone goes off on the tap, not after a
    // round trip. The server stops its own session on `end_call`.
    releaseMicrophone("idle");
    setNotice(null);
    send({ type: "end_call", lang: locale });
    setEnded(true);
    setMissed(false);
    setState("idle");
    setSummaryMissing(false);
    clearSummaryTimer();
    summaryTimer.current = window.setTimeout(() => setSummaryMissing(true), SUMMARY_WAIT_MS);
  };

  const newCall = () => {
    clearSummaryTimer();
    send({ type: "new_call" });
    setLines([]);
    setSuggestions(null);
    callerLang.current = null;
    releaseMicrophone("idle");
    setNotice(null);
    setSummary(null);
    setEnded(false);
    setSummaryMissing(false);
    setMissed(false);
    setDraft("");
    setState("idle");
  };

  return {
    lines,
    state,
    /** False only when the server was asked to listen but has no microphone. */
    noMic: mode === "server" && carrier === null && mic === false,
    connected: socket === "open",
    /** Set when reconnecting is the user's decision, with the reason. */
    stopped: socket === "open" || socket === "connecting" ? null : socket,
    greeted,
    reconnect,
    retrySpeech: () => {
      if (send({ type: "start_capture" })) setNotice("speechLost");
    },
    isTalk: mode === "talk",
    carrier,
    capture,
    paused,
    replying,
    level: () => talk.current?.level ?? 0,
    startListening,
    togglePause,
    notice,
    missed: missed && !ended,
    suggestions,
    draft,
    setDraft,
    sendDraft,
    sendReply,
    sayAgain,
    phoneLine,
    setPhoneLine: (enabled: boolean) => {
      if (send({ type: "set_phone_line", enabled })) setPhoneLine(enabled);
    },
    clonedVoice,
    voiceAvailable,
    setClonedVoice: (enabled: boolean) => {
      if (send({ type: "set_cloned_voice", enabled })) setClonedVoice(enabled);
    },
    ended,
    summary,
    summaryMissing,
    endCall,
    newCall,
  };
}

export type Call = ReturnType<typeof useCall>;
