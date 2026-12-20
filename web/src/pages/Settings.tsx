import { type FormEvent, useState } from "react";
import { api, type User } from "../api";
import { useAuth } from "../auth";
import { Sheet } from "../components/Sheet";
import { errorText } from "../errorText";
import { useI18n } from "../i18n";

export function Settings({ user }: { user: User }) {
  const { m } = useI18n();
  const { signedIn, signedOut } = useAuth();
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    setError("");
    try {
      await work();
    } catch (reason) {
      setError(errorText(reason, m));
    } finally {
      setBusy(false);
    }
  };
  const leave = (work: () => Promise<void>) =>
    run(async () => {
      await work();
      location.hash = "#/";
      signedOut();
    });

  return (
    <Sheet title={m.settings.title}>
      <p className="account-email">{user.email}</p>
      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
      <section className="summary-card form">
        <label className="switch">
          <span className="switch-text">{m.settings.saveHistory}</span>
          <input
            type="checkbox"
            role="switch"
            checked={user.save_history}
            disabled={busy}
            onChange={(e) => {
              const enabled = e.target.checked;
              void run(async () => signedIn(await api.saveHistory(enabled)));
            }}
          />
          <span className="switch-track" aria-hidden="true" />
        </label>
        <p className="summary-note">{m.settings.saveHistoryNote}</p>
      </section>

      <section className="summary-card form">
        <p className="summary-note">{m.settings.signOutAllNote}</p>
        <button
          type="button"
          className="btn-primary"
          disabled={busy}
          onClick={() => leave(api.signOutEverywhere)}
        >
          {m.settings.signOutAll}
        </button>
      </section>

      <form
        className="summary-card form"
        onSubmit={(event: FormEvent) => {
          event.preventDefault();
          void leave(() => api.deleteAccount(password));
        }}
      >
        <p className="summary-note">{m.settings.deleteNote}</p>
        <label className="field">
          {m.account.password}
          <input
            className="composer-input"
            type="password"
            autoComplete="current-password"
            maxLength={128}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        <button type="submit" className="btn-primary btn-danger" disabled={busy || !password}>
          {m.settings.deleteAccount}
        </button>
      </form>
    </Sheet>
  );
}
