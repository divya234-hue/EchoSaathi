import { type ReactNode, useEffect, useId, useRef, useState } from "react";

/**
 * A button that opens a small panel of ordinary buttons and links, so Tab and
 * Enter work without a custom widget. Escape closes it and returns focus to the
 * button; a tap elsewhere, or moving focus out, closes it.
 */
export function Popover({
  label,
  trigger,
  className = "",
  children,
}: {
  label: string;
  trigger: ReactNode;
  className?: string;
  children: (close: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const id = useId();

  const close = () => {
    setOpen(false);
    button.current?.focus();
  };

  useEffect(() => {
    if (!open) return;
    const outside = (event: Event) => {
      if (!wrap.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setOpen(false);
      button.current?.focus();
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div className="popover" ref={wrap}>
      <button
        ref={button}
        type="button"
        className="btn-icon"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        aria-label={label}
        title={label}
        onClick={() => setOpen((value) => !value)}
      >
        {trigger}
      </button>
      {open && (
        <div id={id} role="group" aria-label={label} className={`popover-panel ${className}`}>
          {children(close)}
        </div>
      )}
    </div>
  );
}
