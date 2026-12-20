import { useEffect, useRef } from "react";
import { useI18n } from "../i18n";
import type { Summary } from "../types";

/**
 * What the call ends on: who it was, what was agreed and what is next. The
 * fields come from the server; nothing here is invented when they are missing.
 */
export function SummaryCard({ summary, missing }: { summary: Summary | null; missing: boolean }) {
  const { m, formats } = useI18n();
  const heading = useRef<HTMLHeadingElement>(null);
  // The button that ended the call is gone; keep the keyboard on this screen.
  useEffect(() => heading.current?.focus(), []);

  const duration = (total: number) => {
    const unit = (value: number, name: "minute" | "second") =>
      new Intl.NumberFormat(formats, { style: "unit", unit: name, unitDisplay: "short" }).format(
        value,
      );
    const minutes = Math.floor(total / 60);
    const seconds = unit(total % 60, "second");
    return minutes > 0 ? `${unit(minutes, "minute")} ${seconds}` : seconds;
  };

  return (
    <div className="thread">
      <div className="thread-scroll">
        <section className="thread-inner" aria-labelledby="summary-title">
          <div className="summary" aria-live="polite" aria-busy={!summary && !missing}>
            <p className="summary-eyebrow">
              {summary ? m.summary.eyebrow : m.summary.endedLabel}
            </p>
            <h2 id="summary-title" ref={heading} tabIndex={-1} className="title mt-1">
              {summary ? summary.who : m.summary.endedTitle}
            </h2>
            {summary ? (
              <>
                <dl className="facts">
                  <div>
                    <dt>{m.summary.agreed}</dt>
                    <dd>{summary.agreed}</dd>
                  </div>
                  <div>
                    <dt>{m.summary.next}</dt>
                    <dd>{summary.next}</dd>
                  </div>
                </dl>
                <p className="talk-facts">
                  <span>{m.summary.turns(summary.turns)}</span>
                  <span>{duration(summary.duration_s)}</span>
                </p>
              </>
            ) : (
              <>
                <p className="note mt-3">{missing ? m.summary.missing : m.summary.waiting}</p>
                {!missing && (
                  <div className="mt-4 grid gap-2" aria-hidden="true">
                    <div className="skeleton w-3/4" />
                    <div className="skeleton w-1/2" />
                  </div>
                )}
              </>
            )}
          </div>
        </section>
      </div>
    </div>
  );
}
