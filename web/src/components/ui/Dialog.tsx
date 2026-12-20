import { type ReactNode, useLayoutEffect, useRef, useState } from "react";
import { errorText } from "../../errorText";
import { useI18n } from "../../i18n";
import { Notice } from "./Notice";

/**
 * A modal built on the browser's own <dialog>: it keeps focus inside, closes on
 * Escape and gives focus back. Focus starts on `data-autofocus`, if present.
 */
export function Dialog({
  labelledBy,
  onClose,
  children,
}: {
  labelledBy: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const element = dialog.current;
    element?.showModal();
    element?.querySelector<HTMLElement>("[data-autofocus]")?.focus();
    return () => element?.close();
  }, []);
  return (
    <dialog
      ref={dialog}
      className="dialog"
      aria-labelledby={labelledBy}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
    >
      {children}
    </dialog>
  );
}

/** Asks before something that cannot be undone, and stays open if it fails. */
export function ConfirmDialog({
  title,
  confirm,
  onConfirm,
  onClose,
}: {
  title: string;
  confirm: string;
  /** On success the caller closes the dialog. */
  onConfirm: () => Promise<void>;
  onClose: () => void;
}) {
  const { m } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const cancel = () => {
    if (!busy) onClose();
  };
  const run = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await onConfirm();
    } catch (reason) {
      setError(reason);
      setBusy(false);
    }
  };

  return (
    <Dialog labelledBy="confirm-title" onClose={cancel}>
      <h2 id="confirm-title" className="heading">
        {title}
      </h2>
      {error !== null && <Notice tone="problem">{errorText(error, m)}</Notice>}
      <div className="dialog-actions">
        <button type="button" className="btn" data-autofocus aria-disabled={busy} onClick={cancel}>
          {m.actions.cancel}
        </button>
        <button type="button" className="btn btn-danger" aria-disabled={busy} onClick={run}>
          {busy && <span className="spinner" aria-hidden="true" />}
          {confirm}
        </button>
      </div>
    </Dialog>
  );
}
