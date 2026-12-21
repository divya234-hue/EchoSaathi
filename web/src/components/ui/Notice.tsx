import type { ReactNode } from "react";
import { Icon } from "./Icon";

/** One line of information. A `problem` is announced at once by screen readers. */
export function Notice({
  tone = "info",
  action,
  children,
}: {
  tone?: "info" | "problem";
  /** Something to do about it: a button, or a link to another page. */
  action?:
    | { label: string; run: () => void; /** Shown but inert, e.g. while it runs. */ disabled?: boolean }
    | { label: string; href: string }
    | null;
  children: ReactNode;
}) {
  return (
    <div className="notice" data-tone={tone} role={tone === "problem" ? "alert" : undefined}>
      <Icon name={tone === "problem" ? "warning" : "info"} />
      <div className="notice-text">{children}</div>
      {action &&
        ("href" in action ? (
          <a className="link" href={action.href}>
            {action.label}
          </a>
        ) : (
          <button
            type="button"
            className="link"
            aria-disabled={action.disabled || undefined}
            onClick={action.disabled ? undefined : action.run}
          >
            {action.label}
          </button>
        ))}
    </div>
  );
}
