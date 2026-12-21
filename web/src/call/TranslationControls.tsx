import { useId } from "react";
import { Switch } from "../components/ui/Switch";
import { useI18n } from "../i18n";
import { LOCALES } from "../i18n/locales";
import type { Call } from "./useCall";

/** A language code as the reader would say it, in the interface language. */
export function useLanguageName() {
  const { locale } = useI18n();
  return (code: string | null | undefined) => {
    if (!code) return null;
    try {
      return new Intl.DisplayNames([locale], { type: "language" }).of(code.split("-")[0]) ?? code;
    } catch {
      return code;
    }
  };
}

/**
 * Translation of the other person's words, in the call options. Shown only when
 * the server offers it, and only with the languages this page has copy for. Off
 * until the user turns it on; the server's answer decides what the switch shows.
 */
export function TranslationControls({ call }: { call: Call }) {
  const { m } = useI18n();
  const languageName = useLanguageName();
  const legend = useId();
  const status = useId();
  const { translationLanguages: languages, translationTarget: target } = call;
  if (languages.length === 0) return null;
  const busy = call.translationPending;
  return (
    <div className="translation-controls">
      <Switch
        label={m.translation.toggle}
        caption={m.translation.caption}
        checked={call.translationOn}
        onChange={(enabled) => call.setTranslation(enabled, target)}
      />
      {call.translationOn && languages.length > 1 && (
        <fieldset className="translation-languages" aria-labelledby={legend}>
          <legend id={legend} className="small">
            {m.translation.into}
          </legend>
          {languages.map((code) => {
            const own = LOCALES.find((locale) => locale.code === code)?.native;
            return (
              <label key={code} className="choice">
                <input
                  type="radio"
                  name="translation-target"
                  value={code}
                  checked={target === code}
                  onChange={() => call.setTranslation(true, code)}
                />
                <span className="option-text">
                  <span lang={code}>{own ?? languageName(code)}</span>
                  {own && own !== languageName(code) && (
                    <span className="small">{languageName(code)}</span>
                  )}
                </span>
              </label>
            );
          })}
        </fieldset>
      )}
      <p id={status} className="small translation-status" aria-live="polite">
        {busy
          ? m.translation.waiting
          : call.translationOn && target
            ? m.translation.on(languageName(target) ?? target)
            : ""}
      </p>
    </div>
  );
}
