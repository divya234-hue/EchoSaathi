import { type ReactNode, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Icon } from "../components/ui/Icon";
import { useI18n } from "../i18n";
import type { Line, LineTranslation } from "../types";
import { useLanguageName } from "./TranslationControls";

/** Closer to the end than this still counts as reading the latest words. */
const NEAR_END_PX = 60;

/**
 * The conversation so far. It follows the newest words until the user scrolls
 * up to reread something; then it waits, and offers the way back.
 */
export function Transcript({
  lines,
  speaking,
  onAgain,
  children,
}: {
  lines: Line[];
  /** The oldest waiting reply is being spoken right now. */
  speaking: boolean;
  onAgain: (line: Line) => void;
  /** A notice that belongs after the last line. */
  children?: ReactNode;
}) {
  const { m } = useI18n();
  const languageName = useLanguageName();
  const scroller = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  const [behind, setBehind] = useState(false);

  const toEnd = useCallback(() => {
    const element = scroller.current;
    if (element) element.scrollTop = element.scrollHeight;
  }, []);

  const last = lines[lines.length - 1];
  // biome-ignore lint/correctness/useExhaustiveDependencies: each new line asks for this
  useLayoutEffect(() => {
    if (last?.who === "me") following.current = true; // they just acted at the end
    if (following.current) toEnd();
  }, [last?.id, toEnd]);

  // The box also shrinks when replies wrap or a keyboard opens.
  useEffect(() => {
    const observer = new ResizeObserver(() => {
      if (following.current) toEnd();
    });
    if (scroller.current) observer.observe(scroller.current);
    if (content.current) observer.observe(content.current);
    return () => observer.disconnect();
  }, [toEnd]);

  const beingSpoken = speaking ? lines.find((line) => line.state === "waiting") : undefined;
  return (
    <div className="thread">
      <div
        ref={scroller}
        className="thread-scroll"
        role="log"
        aria-label={m.history.transcript}
        // biome-ignore lint/a11y/noNoninteractiveTabindex: lets the keyboard scroll it
        tabIndex={0}
        onScroll={(event) => {
          const { scrollHeight, scrollTop, clientHeight } = event.currentTarget;
          following.current = scrollHeight - scrollTop - clientHeight < NEAR_END_PX;
          setBehind(!following.current);
        }}
      >
        <div ref={content} className="thread-inner">
          <ul className="turns">
            {lines.map((line, index) => (
              <Turn
                key={line.id}
                line={line}
                previous={lines[index - 1]}
                language={line.who === "caller" ? languageName(line.lang) : null}
                speaking={line === beingSpoken}
                onAgain={() => onAgain(line)}
              />
            ))}
            {children && <li>{children}</li>}
          </ul>
        </div>
      </div>
      {behind && (
        <button
          type="button"
          className="btn latest"
          onClick={() => {
            following.current = true;
            setBehind(false);
            toEnd();
            scroller.current?.focus(); // this button is about to disappear
          }}
        >
          <Icon name="down" />
          {m.call.latest}
        </button>
      )}
    </div>
  );
}

function Turn({
  line,
  previous,
  language,
  speaking,
  onAgain,
}: {
  line: Line;
  previous?: Line;
  language?: string | null;
  speaking: boolean;
  onAgain: () => void;
}) {
  const { m } = useI18n();
  if (line.who === "gap") return <li className="gap-marker">{m.call.gap}</li>;

  // Shown when the speaker or language changes; always there for screen readers.
  const changed = previous?.who !== line.who || (language && previous.lang !== line.lang);
  const name = line.who === "me" ? m.history.me : m.history.caller;
  // "Original" only where a translation is, or will be, shown beside it.
  const translated = line.translation && !line.translation.same;
  return (
    <li className={`turn turn-${line.who}`}>
      <span className={changed ? "turn-who" : "sr-only"}>
        {language ? `${name} – ${language}` : name}
      </span>
      <div className={`bubble bubble-${line.who}`}>
        {translated && <span className="bubble-label">{m.translation.original}</span>}
        <p className="bubble-text" lang={line.lang ?? undefined}>
          {line.text}
        </p>
        {line.latency_ms !== undefined && (
          <small className="bubble-meta">{line.latency_ms} ms</small>
        )}
      </div>
      {line.translation && <TranslationOf translation={line.translation} />}
      {line.state === "waiting" && (
        <span className="turn-state">
          <span className="spinner" aria-hidden="true" />
          {speaking ? m.status.speaking : m.call.waiting}
        </span>
      )}
      {(line.state === "failed" || line.state === "unsure") && (
        <span className="turn-state">
          <Icon name="warning" />
          {m.call[line.state]}
          <button type="button" className="link" onClick={onAgain}>
            {m.call.again}
          </button>
        </span>
      )}
    </li>
  );
}

/**
 * A caller line's translation, below the original and never instead of it.
 *
 * The log around it announces what is added. "Translating…" is hidden from
 * screen readers, so each line is announced once, when its result arrives.
 */
function TranslationOf({ translation }: { translation: LineTranslation }) {
  const { m } = useI18n();
  const languageName = useLanguageName();
  const { state, lang, text } = translation;
  if (translation.same) return null; // already in that language: nothing to add
  if (state === "translating")
    return (
      <span className="turn-state translation-pending" aria-hidden="true">
        <span className="spinner" />
        {m.translation.translating}
      </span>
    );
  if (state === "translated" && text)
    return (
      <div className="translation" data-state="translated">
        <span className="bubble-label">{m.translation.label(languageName(lang) ?? lang)}</span>
        <p className="translation-text" lang={lang}>
          {text}
        </p>
      </div>
    );
  const sentence =
    state === "busy"
      ? m.translation.busy
      : state === "unsupported"
        ? m.translation.unsupported
        : state === "failed"
          ? m.translation.failed
          : m.translation.skipped;
  return (
    <span className="turn-state translation-note" data-state={state}>
      <Icon name="warning" />
      {sentence}
    </span>
  );
}
