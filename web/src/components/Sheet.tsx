import { type ReactNode, useEffect, useRef } from "react";
import { useI18n } from "../i18n";

/** A full page over the call, with one way back. `wide` uses the room on a large screen. */
export function Sheet({
  title,
  wide = false,
  children,
}: {
  title: string;
  wide?: boolean;
  children: ReactNode;
}) {
  const { m } = useI18n();
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);

  return (
    <div className="sheet-cover">
      <div className={`screen sheet ${wide ? "sheet-wide" : ""}`}>
        <header className="sheet-top">
          <a className="link" href="#/">
            ← {m.account.back}
          </a>
          <h1 ref={heading} tabIndex={-1} className="empty-title">
            {title}
          </h1>
        </header>
        <main className="app-thread">{children}</main>
      </div>
    </div>
  );
}
