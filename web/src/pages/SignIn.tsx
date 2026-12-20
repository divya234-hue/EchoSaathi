import { type FormEvent, useEffect, useRef, useState } from "react";
import { ApiError, api } from "../api";
import { useAuth } from "../auth";
import { Brand } from "../components/Brand";
import { Mascot } from "../components/Mascot";
import { LanguageMenu, ThemeMenu } from "../components/Preferences";
import { Field } from "../components/ui/Field";
import { Notice } from "../components/ui/Notice";
import { errorText } from "../errorText";
import { useI18n } from "../i18n";
import type { Messages } from "../i18n/types";

const MIN_PASSWORD = 10;

type ErrorCode = keyof Messages["errors"];
type Problems = { email?: ErrorCode; password?: ErrorCode };

/** Server answers that are about one field, and belong beside it. */
const FIELD_OF: Record<string, keyof Problems> = {
  email_taken: "email",
  invalid_email: "email",
};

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
  const [problems, setProblems] = useState<Problems>({});
  const [failure, setFailure] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const emailBox = useRef<HTMLInputElement>(null);
  const passwordBox = useRef<HTMLInputElement>(null);

  const title = registering ? m.account.register : m.account.signIn;
  useEffect(() => emailBox.current?.focus(), []);
  useEffect(() => {
    document.title = `${title} – EchoSaathi`;
  }, [title]);

  /** Focus goes to the first field to fix, whose message is then read out. */
  const report = (found: Problems) => {
    setProblems(found);
    (found.email ? emailBox : passwordBox).current?.focus();
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const address = email.trim();
    const found: Problems = {};
    if (!address) found.email = "missing_email";
    else if (!/^[^@\s]+@[^@\s]+\.[^@\s.]+$/.test(address)) found.email = "invalid_email";
    if (!password) found.password = "missing_password";
    else if (registering && password.length < MIN_PASSWORD) found.password = "short_password";
    setFailure(null);
    if (found.email || found.password) return report(found);

    setProblems({});
    setBusy(true);
    try {
      signedIn(await (registering ? api.register : api.signIn)(address, password));
    } catch (reason) {
      setBusy(false);
      const code = reason instanceof ApiError ? reason.code : "";
      if (FIELD_OF[code]) report({ [FIELD_OF[code]]: code as ErrorCode });
      else setFailure(reason);
    }
  };

  const said = (code?: ErrorCode) => (code ? m.errors[code] : undefined);
  return (
    <div className="welcome lattice">
      <header className="welcome-top">
        <Brand />
        <div className="tools">
          <LanguageMenu />
          <ThemeMenu />
        </div>
      </header>
      <main className="welcome-main">
        <div className="welcome-story">
          <Mascot state="listening" size={168} />
          <p className="title">{m.empty.title}</p>
          <div className="grid gap-3">
            {m.tour.steps.slice(0, 2).map((step) => (
              <p key={step.title} className="note">
                {step.body}
              </p>
            ))}
          </div>
        </div>
        <form className="welcome-form" onSubmit={submit} noValidate>
          <h1 className="title">{title}</h1>
          {expired && failure === null && <Notice>{m.account.expired}</Notice>}
          {failure !== null && <Notice tone="problem">{errorText(failure, m)}</Notice>}
          <Field
            ref={emailBox}
            label={m.account.email}
            type="email"
            autoComplete="username"
            maxLength={254}
            required
            value={email}
            error={said(problems.email)}
            onChange={(event) => {
              setEmail(event.target.value);
              setProblems({ ...problems, email: undefined });
            }}
          />
          <Field
            ref={passwordBox}
            label={m.account.password}
            type="password"
            autoComplete={registering ? "new-password" : "current-password"}
            maxLength={128}
            required
            value={password}
            // The error says the same thing, so only one of them is shown.
            hint={registering && !problems.password ? m.account.passwordHint : undefined}
            error={said(problems.password)}
            onChange={(event) => {
              setPassword(event.target.value);
              setProblems({ ...problems, password: undefined });
            }}
          />
          <button type="submit" className="btn btn-primary" aria-disabled={busy}>
            {busy && <span className="spinner" aria-hidden="true" />}
            {busy ? m.account.working : title}
          </button>
          {registrationOpen && (
            <button
              type="button"
              className="link welcome-switch"
              onClick={() => {
                setRegistering(!registering);
                setProblems({});
                setFailure(null);
              }}
            >
              {registering ? m.account.haveAccount : m.account.needAccount}
            </button>
          )}
        </form>
      </main>
    </div>
  );
}
