import { useEffect, useRef } from "react";
import { Icon } from "../components/ui/Icon";
import { Notice } from "../components/ui/Notice";
import { useI18n } from "../i18n";
import type { Call } from "./useCall";

/**
 * This device's microphone: what it is doing, how loud it hears, and one button
 * that starts, pauses or resumes it. The button keeps its place, and its focus.
 */
export function Microphone({ call }: { call: Call }) {
  const { m } = useI18n();
  const { capture, paused, replying } = call;
  const on = capture === "ready";
  const starting = capture === "starting";
  const failure =
    on || starting || capture === "idle"
      ? null
      : capture === "error"
        ? m.talk.failed
        : m.talk[capture];
  const state = !on ? "off" : paused ? "paused" : replying ? "replying" : "on";

  let action = m.talk.start;
  if (on) action = paused ? m.mic.resume : m.mic.pause;
  else if (starting) action = m.talk.starting;
  else if (failure) action = m.notices.tryAgain;

  return (
    <div className="mic" data-state={state}>
      {failure && <Notice tone="problem">{failure}</Notice>}
      <p className="mic-state" role="status">
        <Icon name={state === "on" ? "mic" : "micOff"} />
        {m.mic[state]}
        {state === "on" && <Level read={call.level} />}
      </p>
      <button
        type="button"
        className={on && !paused ? "btn" : "btn btn-primary"}
        disabled={!on && !call.connected}
        aria-disabled={starting}
        onClick={on ? call.togglePause : call.startListening}
      >
        {starting ? (
          <span className="spinner" aria-hidden="true" />
        ) : (
          <Icon name={on && !paused ? "micOff" : "mic"} />
        )}
        {action}
      </button>
    </div>
  );
}

/** Where each bar of the meter starts to rise. */
const BARS = [0.1, 0.3, 0.5, 0.7];

/** A real reading from the microphone, so silence looks like silence. */
function Level({ read }: { read: () => number }) {
  const bars = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    let frame = 0;
    let shown = 0;
    const draw = () => {
      shown = Math.max(read(), shown * 0.9);
      for (const [index, bar] of [...(bars.current?.children ?? [])].entries()) {
        const height = Math.min(1, Math.max(0.15, (shown - BARS[index]) * 5));
        (bar as HTMLElement).style.transform = `scaleY(${height})`;
      }
      frame = requestAnimationFrame(draw);
    };
    frame = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(frame);
  }, [read]);
  return (
    <span ref={bars} className="mic-level" aria-hidden="true">
      {BARS.map((bar) => (
        <i key={bar} />
      ))}
    </span>
  );
}
