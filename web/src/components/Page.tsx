import { type ReactNode, useEffect, useRef } from "react";

/** A page that covers the call. Its heading takes focus, as a page load would. */
export function Page({
  title,
  narrow = false,
  above,
  children,
}: {
  title: string;
  narrow?: boolean;
  above?: ReactNode;
  children: ReactNode;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);
  return (
    <main className="page lattice" tabIndex={-1}>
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
