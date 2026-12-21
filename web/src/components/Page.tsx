import { type ReactNode, useEffect, useRef } from "react";

/** A page that covers the call. Its heading takes focus, as a page load would. */
export function Page({
  title,
  narrow = false,
  lang,
  above,
  children,
}: {
  title: string;
  narrow?: boolean;
  /** A page written in one language only, so screen readers pronounce it right. */
  lang?: string;
  above?: ReactNode;
  children: ReactNode;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);
  return (
    <main className="page lattice" tabIndex={-1} lang={lang}>
      <div className={`page-inner ${narrow ? "page-narrow" : ""}`}>
        {above}
        <h1 ref={heading} tabIndex={-1} className="title page-head">
          {title}
        </h1>
        {children}
      </div>
    </main>
  );
}
