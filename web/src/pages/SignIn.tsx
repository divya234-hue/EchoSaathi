import { type FormEvent, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { useAuth } from "../auth";
import { LanguageMenu } from "../components/LanguageMenu";
import { Mascot } from "../components/Mascot";
import { errorText } from "../errorText";
import { useI18n } from "../i18n";

const MIN_PASSWORD = 10;

export function SignIn({
  registrationOpen,
  expired,
}: {
  registrationOpen: boolean;
  expired: boolean;
}) {
  const { m } = useI18n();
  const { signedIn } = useAuth();
  const [registering, setRegistering] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState(expired ? m.account.expired : "");
  const [busy, setBusy] = useState(false);
  const first = useRef<HTMLInputElement>(null);
  useEffect(() => first.current?.focus(), []);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const address = email.trim();
    if (!/^[^@\s]+@[^@\s]+\.[^@\s.]+$/.test(address)) return setError(m.errors.invalid_email);
    if (registering && password.length < MIN_PASSWORD) return setError(m.errors.short_password);
    setBusy(true);
    setError("");
    try {
      signedIn(await (registering ? api.register : api.signIn)(address, password));
    } catch (reason) {
      setError(errorText(reason, m));
      setBusy(false);
    }
  };

  const title = registering ? m.account.register : m.account.signIn;
  return (
    <div className="screen sheet justify-center p-5">
      <div className="mb-5 flex items-center justify-between">
        <Mascot state="idle" size={64} />
        <LanguageMenu />
      </div>
      <p className="font-display text-xl text-ink">EchoSaathi</p>
      <h1 className="empty-title mb-5">{title}</h1>
      <form className="summary-card form" onSubmit={submit} noValidate>
        <label className="field">
          {m.account.email}
          <input
            ref={first}
            className="composer-input"
            type="email"
            autoComplete="username"
            maxLength={254}
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </label>
        <label className="field">
          {m.account.password}
          <input
            className="composer-input"
            type="password"
            autoComplete={registering ? "new-password" : "current-password"}
            aria-describedby={registering ? "password-hint" : undefined}
            maxLength={128}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        {registering && <small id="password-hint">{m.account.passwordHint}</small>}
        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
        <button type="submit" className="btn-primary" disabled={busy || !email || !password}>
          {busy ? m.account.working : title}
        </button>
      </form>
      {registrationOpen && (
        <button
          type="button"
          className="link mt-4"
          onClick={() => {
            setRegistering(!registering);
            setError("");
          }}
        >
          {registering ? m.account.haveAccount : m.account.needAccount}
        </button>
      )}
    </div>
  );
}
