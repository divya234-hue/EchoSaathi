import { useEffect, useRef } from "react";
import { Microphone } from "./call/Microphone";
import { SummaryCard } from "./call/Summary";
import { Transcript } from "./call/Transcript";
import { TranslationControls, useLanguageName } from "./call/TranslationControls";
import { type Call, useCall } from "./call/useCall";
import { Mascot, type MascotState } from "./components/Mascot";
import { PeacockField } from "./components/PeacockField";
import { Icon } from "./components/ui/Icon";
import { Notice } from "./components/ui/Notice";
import { Popover } from "./components/ui/Popover";
import { Switch } from "./components/ui/Switch";
import { useI18n } from "./i18n";

/** Server state → mascot face. The mascot is the state indicator, not decoration. */
function face(call: Call): MascotState {
  if (call.missed || call.state === "error") return "unsure";
  if (call.state === "speaking" || call.state === "listening") return call.state;
  return "idle";
}

/**
 * The live call: the other person's words, the user's replies, and the state of
 * the connection and microphone. It ends on a summary, not on a chat bubble.
 *
 * All chrome comes from the active locale; what was said is shown in the
 * language the recogniser reported for that line.
 */
export default function App({
  getTicket,
  covered,
  onLive,
}: {
  /** Null when the server runs without accounts. */
  getTicket: (() => Promise<string>) | null;
  /** Another page is on top. The call goes on, unseen. */
  covered: boolean;
  onLive: (live: boolean) => void;
}) {
  const { locale, m } = useI18n();
  const call = useCall(getTicket, locale);
  const { lines, ended, isTalk, carrier } = call;

  const empty = lines.length === 0 && !ended;
  const live = !ended && (lines.length > 0 || carrier !== null || call.capture === "ready");
  useEffect(() => onLive(live), [live, onLive]);

  // "New call" disappears when it is pressed; keep the keyboard on this screen.
  const screen = useRef<HTMLElement>(null);
  const wasEnded = useRef(false);
  useEffect(() => {
    if (wasEnded.current && !ended) screen.current?.focus();
    wasEnded.current = ended;
  }, [ended]);

  const ownMicrophone = isTalk && !carrier;
  const canReply = !ended && !(ownMicrophone && call.capture !== "ready");

  return (
    <main
      ref={screen}
      tabIndex={-1}
      inert={covered}
      className="call lattice"
      data-empty={empty}
      data-replies={canReply}
    >
      <h1 className="sr-only">{m.nav.call}</h1>
      <PeacockField className="peacock-field" />
      <CallBar call={call} live={live} />

      {ended ? (
        <SummaryCard summary={call.summary} missing={call.summaryMissing} />
      ) : empty ? (
        <div className="thread">
          <div className="thread-scroll">
            <div className="thread-inner empty">
              <Mascot state={face(call)} size={116} />
              {call.missed ? (
                <Missed />
              ) : (
                <>
                  <h2 className="title">{m.empty.title}</h2>
                  <p className="note">{canReply ? m.empty.body : m.talk.hint}</p>
                </>
              )}
            </div>
          </div>
        </div>
      ) : (
        <Transcript lines={lines} speaking={call.state === "speaking"} onAgain={call.sayAgain}>
          {call.missed && <Missed />}
        </Transcript>
      )}

      {canReply && <Replies call={call} />}

      <div className="call-foot">
        <CallNotice call={call} />
        {ended && (
          <button type="button" className="btn btn-primary" onClick={call.newCall}>
            {m.call.new}
          </button>
        )}
        {!ended && ownMicrophone && <Microphone call={call} />}
        {canReply && <Composer call={call} />}
      </div>
    </main>
  );
}

/** What is happening now, always in words, with the controls for the whole call. */
function CallBar({ call, live }: { call: Call; live: boolean }) {
  const { m } = useI18n();
  const languageName = useLanguageName();
  const { label, tone } = callStatus(call, m);
  const into = call.translationOn && !call.ended ? call.translationTarget : null;
  return (
    <div className="call-bar">
      <p className="status" role="status" data-state={tone}>
        <span className="status-dots" aria-hidden="true">
          <i />
          <i />
          <i />
        </span>
        <span className="status-label">{label}</span>
        {call.carrier?.from && <span className="status-caller">{call.carrier.from}</span>}
      </p>
      {/* Outside the status line, so that it is read when found, not on every change. */}
      {into && (
        <span className="translation-badge">
          {m.translation.on(languageName(into) ?? into)}
        </span>
      )}
      {live && (
        <button type="button" className="btn btn-danger" onClick={call.endCall}>
          <Icon name="stop" />
          {m.call.end}
        </button>
      )}
      {/* Last, so that its panel opens inside a narrow screen. */}
      {!call.ended && (
        <Popover label={m.call.options} trigger={<Icon name="sliders" />} className="call-options">
          {() => (
            <>
              <Switch
                label={m.toggles.phoneLine}
                caption={m.toggles.phoneLineCaption}
                checked={call.phoneLine}
                onChange={call.setPhoneLine}
              />
              {/* Without a cloned voice on the server, this could do nothing. */}
              {call.voiceAvailable && (
                <Switch
                  label={m.toggles.myVoice}
                  caption={m.toggles.myVoiceCaption}
                  checked={call.clonedVoice}
                  onChange={call.setClonedVoice}
                />
              )}
              <TranslationControls call={call} />
            </>
          )}
        </Popover>
      )}
    </div>
  );
}

function callStatus(
  call: Call,
  m: ReturnType<typeof useI18n>["m"],
): { label: string; tone: string } {
  const problem = (label: string) => ({ label, tone: "error" });
  if (call.stopped) return problem(m.status.error);
  if (!call.connected) return problem(call.greeted ? m.status.reconnecting : m.status.connecting);
  if (call.ended) return { label: m.summary.endedLabel, tone: "idle" };
  if (call.carrier) return { label: m.carrier.live, tone: call.state };
  if (call.noMic) return problem(m.status.noMic);
  if (call.state === "error") return problem(m.status.error);
  if (call.missed) return { label: m.status.repeat, tone: "missed" };
  const label = m.status[call.state as "listening" | "thinking" | "speaking"] ?? m.status.ready;
  return { label, tone: call.state };
}

/** A problem the user can read about, and fix if there is something to do. */
function CallNotice({ call }: { call: Call }) {
  const { m } = useI18n();
  const { stopped, notice } = call;
  if (stopped)
    return (
      <Notice tone="problem" action={{ label: m.notices.reconnect, run: call.reconnect }}>
        {m.notices[stopped]}
      </Notice>
    );
  const lost = !call.connected && call.greeted && !call.ended;
  // In talk mode this failure is explained beside the button that retries it.
  const shown = call.isTalk && notice === "speechFailed" ? null : notice;
  // Only an unsent reply is news while the connection is down.
  if (lost && shown !== "notSent") return <Notice tone="problem">{m.call.lost}</Notice>;
  if (!shown) return null;
  return (
    <Notice
      tone="problem"
      action={shown === "speechFailed" ? { label: m.notices.tryAgain, run: call.retrySpeech } : null}
    >
      {m.notices[shown]}
    </Notice>
  );
}

function Replies({ call }: { call: Call }) {
  const { m } = useI18n();
  const { suggestions } = call;
  return (
    <section
      className="replies"
      aria-labelledby="replies-title"
      data-suggested={suggestions !== null}
    >
      <h2 id="replies-title" className="replies-title">
        {suggestions ? m.call.suggested : m.quickReplies}
      </h2>
      <ul className="replies-list">
        {(suggestions?.chips ?? m.chips).map((text) => (
          <li key={text}>
            <button
              type="button"
              className="btn reply"
              lang={suggestions?.lang ?? undefined}
              onClick={() => call.sendReply(text)}
            >
              <Icon name="speak" />
              {text}
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Composer({ call }: { call: Call }) {
  const { m } = useI18n();
  return (
    <form
      className="composer"
      onSubmit={(event) => {
        event.preventDefault();
        call.sendDraft();
      }}
    >
      <input
        value={call.draft}
        onChange={(event) => call.setDraft(event.target.value)}
        maxLength={500}
        placeholder={m.composer.placeholder}
        aria-label={m.composer.aria}
        className="input"
        enterKeyHint="send"
        autoComplete="off"
      />
      <button type="submit" className="btn btn-primary" disabled={!call.draft.trim()}>
        {m.composer.send}
      </button>
    </form>
  );
}

/** Speech too short or noisy to trust. A notice, never shown as the caller's words. */
function Missed() {
  const { m } = useI18n();
  return (
    <div className="retry" role="status">
      <Icon name="help" />
      <div>
        <p className="retry-main">{m.retry.main}</p>
        <p className="small">{m.retry.sub}</p>
      </div>
    </div>
  );
}
