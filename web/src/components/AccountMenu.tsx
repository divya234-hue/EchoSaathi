import { useEffect, useRef, useState } from "react";
import { api, type User } from "../api";
import { useAuth } from "../auth";
import { useI18n } from "../i18n";

/** Same interaction contract as the language and theme menus. */
export function AccountMenu({ user, onHelp }: { user: User; onHelp: () => void }) {
  const { m } = useI18n();
  const { signedOut } = useAuth();
  const [open, setOpen] = useState(false);
  const [failed, setFailed] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const onPointer = (event: PointerEvent) => {
      if (!wrap.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
        trigger.current?.focus();
      }
    };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const signOut = async () => {
    setFailed(false);
    try {
      await api.signOut();
      signedOut();
    } catch {
      // Still signed in on the server, so the page must not claim otherwise.
      setFailed(true);
    }
  };

  return (
    <div className="relative" ref={wrap}>
      <button
        ref={trigger}
        type="button"
        className="icon-btn"
        aria-expanded={open}
        aria-controls="account-menu"
        aria-label={`${m.account.menu}: ${user.email}`}
        onClick={() => setOpen((value) => !value)}
      >
        <span aria-hidden="true" className="text-[17px] uppercase">
          {user.email[0]}
        </span>
      </button>
      {open && (
        <div id="account-menu" className="lang-menu">
          <p className="account-email">{user.email}</p>
          <a className="lang-option" href="#/dashboard" onClick={() => setOpen(false)}>
            {m.history.title}
          </a>
          <a className="lang-option" href="#/settings" onClick={() => setOpen(false)}>
            {m.settings.title}
          </a>
          <button
            type="button"
            className="lang-option"
            onClick={() => {
              setOpen(false);
              onHelp();
            }}
          >
            {m.header.help}
          </button>
          <button type="button" className="lang-option" onClick={signOut}>
            {m.account.signOut}
          </button>
          {failed && (
            <p className="form-error" role="alert">
              {m.errors.unknown}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
