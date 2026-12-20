import { type FormEvent, useRef, useState } from "react";
import { api, type User } from "../api";
import { useAuth } from "../auth";
import { Page } from "../components/Page";
import { ThemeSwatch } from "../components/Preferences";
import { Field } from "../components/ui/Field";
import { Notice } from "../components/ui/Notice";
import { Switch } from "../components/ui/Switch";
import { errorText } from "../errorText";
import { LOCALES, useI18n } from "../i18n";
import { THEME_NAMES, THEMES, useTheme } from "../theme";

type Part = "privacy" | "sessions" | "delete";

export function Settings({ user }: { user: User }) {
  const { m, locale, formats, setLocale } = useI18n();
  const { theme, setTheme } = useTheme();
  const { signedIn, signedOut } = useAuth();
  const [password, setPassword] = useState("");
  const [missing, setMissing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<{ part: Part; error: unknown } | null>(null);
  const passwordBox = useRef<HTMLInputElement>(null);

  const run = async (part: Part, work: () => Promise<void>) => {
    if (busy) return;
    setBusy(true);
    setFailure(null);
    try {
      await work();
    } catch (error) {
      setFailure({ part, error });
    } finally {
      setBusy(false);
    }
  };
  const leave = (part: Part, work: () => Promise<void>) =>
    run(part, async () => {
      await work();
      location.hash = "#/";
      signedOut();
    });
  /** Beside the control that failed, not at the top of a long page. */
  const problem = (part: Part) =>
    failure?.part === part && <Notice tone="problem">{errorText(failure.error, m)}</Notice>;

  const deleteAccount = (event: FormEvent) => {
    event.preventDefault();
    if (!password) {
      setMissing(true);
      passwordBox.current?.focus();
      return;
    }
    void leave("delete", () => api.deleteAccount(password));
  };

  const created = new Date(user.created_at).toLocaleDateString(formats, { dateStyle: "long" });
  return (
    <Page title={m.settings.title} narrow>
      <div className="stack">
        <section className="section" aria-labelledby="set-account">
          <h2 id="set-account" className="heading">
            {m.settings.account}
          </h2>
          <div>
            <p className="wrap-anywhere">{user.email}</p>
            <p className="small">{m.account.since(created)}</p>
          </div>
        </section>

        <section className="section" aria-labelledby="set-look">
          <h2 id="set-look" className="heading">
            {m.settings.appearance}
          </h2>
          <fieldset>
            <legend className="field-label">{m.header.language}</legend>
            <div className="choices">
              {LOCALES.map((option) => (
                <button
                  key={option.code}
                  type="button"
                  className="btn"
                  lang={option.code}
                  aria-pressed={option.code === locale}
                  onClick={() => setLocale(option.code)}
                >
                  {option.native}
                </button>
              ))}
            </div>
          </fieldset>
          <fieldset>
            <legend className="field-label">{m.header.theme}</legend>
            <div className="choices">
              {THEMES.map((option) => (
                <button
                  key={option}
                  type="button"
                  className="btn"
                  lang="en"
                  aria-pressed={option === theme}
                  onClick={() => setTheme(option)}
                >
                  <ThemeSwatch theme={option} />
                  {THEME_NAMES[option]}
                </button>
              ))}
            </div>
          </fieldset>
        </section>

        <section className="section" aria-labelledby="set-privacy">
          <h2 id="set-privacy" className="heading">
            {m.settings.privacy}
          </h2>
          <Switch
            label={m.settings.saveHistory}
            checked={user.save_history}
            disabled={busy}
            onChange={(enabled) =>
              void run("privacy", async () => signedIn(await api.saveHistory(enabled)))
            }
          />
          <p className="small">{m.settings.saveHistoryNote}</p>
          {problem("privacy")}
        </section>

        <section className="section" aria-labelledby="set-sessions">
          <h2 id="set-sessions" className="heading">
            {m.settings.sessions}
          </h2>
          <p className="small">{m.settings.signOutAllNote}</p>
          {problem("sessions")}
          <button
            type="button"
            className="btn"
            aria-disabled={busy}
            onClick={() => void leave("sessions", api.signOutEverywhere)}
          >
            {m.settings.signOutAll}
          </button>
        </section>

        <form
          className="section section-danger"
          aria-labelledby="set-delete"
          onSubmit={deleteAccount}
          noValidate
        >
          <h2 id="set-delete" className="heading">
            {m.settings.deleteAccount}
          </h2>
          <p className="small">{m.settings.deleteNote}</p>
          <Field
            ref={passwordBox}
            label={m.account.password}
            type="password"
            autoComplete="current-password"
            maxLength={128}
            required
            value={password}
            error={missing ? m.errors.missing_password : undefined}
            onChange={(event) => {
              setPassword(event.target.value);
              setMissing(false);
            }}
          />
          {problem("delete")}
          <button type="submit" className="btn btn-danger" aria-disabled={busy}>
            {m.settings.deleteAccount}
          </button>
        </form>
      </div>
    </Page>
  );
}
