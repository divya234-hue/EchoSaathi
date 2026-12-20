import { LOCALES, useI18n } from "../i18n";
import { THEME_COLOURS, THEME_NAMES, THEMES, type Theme, useTheme } from "../theme";
import { Icon } from "./ui/Icon";
import { Popover } from "./ui/Popover";

/** Language and theme, in the top bar of every screen. */
export function LanguageMenu() {
  const { locale, setLocale, m } = useI18n();
  const current = LOCALES.find((l) => l.code === locale) ?? LOCALES[0];
  return (
    <Popover
      // The visible code comes first, so speech control finds the button by it.
      label={`${current.short} – ${m.header.language}: ${current.native}`}
      trigger={
        <span className="lang-trigger">
          <Icon name="globe" />
          {current.short}
        </span>
      }
    >
      {(close) =>
        LOCALES.map((option) => (
          <button
            key={option.code}
            type="button"
            className="option"
            aria-pressed={option.code === locale}
            onClick={() => {
              setLocale(option.code);
              close();
            }}
          >
            <span className="option-text">
              <span lang={option.code}>{option.native}</span>
              {option.label !== option.native && (
                <span className="small" lang="en">
                  {option.label}
                </span>
              )}
            </span>
            {option.code === locale && <Icon name="check" />}
          </button>
        ))
      }
    </Popover>
  );
}

export function ThemeMenu() {
  const { m } = useI18n();
  const { theme, setTheme } = useTheme();
  return (
    <Popover label={`${m.header.theme}: ${THEME_NAMES[theme]}`} trigger={<Icon name="contrast" />}>
      {(close) =>
        THEMES.map((option) => (
          <button
            key={option}
            type="button"
            className="option"
            aria-pressed={theme === option}
            onClick={() => {
              setTheme(option);
              close();
            }}
          >
            <ThemeSwatch theme={option} />
            <span className="option-text" lang="en">
              {THEME_NAMES[option]}
            </span>
            {theme === option && <Icon name="check" />}
          </button>
        ))
      }
    </Popover>
  );
}

export function ThemeSwatch({ theme }: { theme: Theme }) {
  return (
    <span className="theme-swatch" aria-hidden="true">
      {THEME_COLOURS[theme].map((colour) => (
        <i key={colour} style={{ background: colour }} />
      ))}
    </span>
  );
}
