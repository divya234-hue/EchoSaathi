import { useEffect, useId, useRef, useState } from "react";
import type { Filters } from "../api";
import { Icon } from "../components/ui/Icon";
import { useI18n } from "../i18n";

const TYPING_PAUSE_MS = 300;
export const NO_FILTERS: Filters = { q: "", from: "", to: "" };

/** `YYYY-MM-DD`, as a date field has it, some days before today where the user is. */
function dayBefore(days: number): string {
  const date = new Date();
  date.setDate(date.getDate() - days);
  const two = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())}`;
}

/** Text and dates. On a phone the dates wait behind a button, so results stay in view. */
export function FilterForm({
  filters,
  filtering,
  backwards,
  onChange,
}: {
  filters: Filters;
  filtering: boolean;
  backwards: boolean;
  onChange: (filters: Filters) => void;
}) {
  const { m } = useI18n();
  const id = useId();
  const [text, setText] = useState(filters.q);
  const [open, setOpen] = useState(Boolean(filters.from || filters.to));
  const search = useRef<HTMLInputElement>(null);

  // Any other change sends the text too, and restarts this with nothing left to send.
  useEffect(() => {
    if (text === filters.q) return;
    const timer = window.setTimeout(() => onChange({ ...filters, q: text }), TYPING_PAUSE_MS);
    return () => window.clearTimeout(timer);
  }, [text, filters, onChange]);

  const today = dayBefore(0);
  const shortcuts = [
    { label: m.history.week, from: dayBefore(6) },
    { label: m.history.month, from: dayBefore(29) },
  ];

  return (
    <form
      role="search"
      className="filters panel"
      data-open={open}
      onSubmit={(event) => {
        event.preventDefault();
        if (text !== filters.q) onChange({ ...filters, q: text });
      }}
    >
      <label className="field">
        <span className="field-label">{m.history.search}</span>
        <input
          ref={search}
          className="input"
          type="search"
          maxLength={100}
          autoComplete="off"
          value={text}
          onChange={(event) => setText(event.target.value)}
        />
      </label>
      <button
        type="button"
        className="btn filters-toggle"
        aria-expanded={open}
        aria-controls={`${id}-dates`}
        onClick={() => setOpen(!open)}
      >
        <Icon name="calendar" />
        {m.history.dates}
      </button>
      <div id={`${id}-dates`} className="filters-dates">
        {(["from", "to"] as const).map((end) => (
          <label key={end} className="field">
            <span className="field-label">{m.history[end]}</span>
            <input
              className="input"
              type="date"
              value={filters[end]}
              aria-invalid={backwards || undefined}
              aria-describedby={backwards ? `${id}-error` : undefined}
              onChange={(event) => onChange({ ...filters, q: text, [end]: event.target.value })}
            />
          </label>
        ))}
      </div>
      <div className="filters-quick">
        {shortcuts.map(({ label, from }) => (
          <button
            key={label}
            type="button"
            className="btn"
            aria-pressed={filters.from === from && filters.to === today}
            onClick={() => onChange({ q: text, from, to: today })}
          >
            {label}
          </button>
        ))}
      </div>
      {backwards && (
        <p id={`${id}-error`} role="alert" className="field-error">
          <Icon name="warning" />
          {m.history.badDates}
        </p>
      )}
      {(filtering || text) && (
        <button
          type="button"
          className="link"
          onClick={() => {
            setText("");
            onChange(NO_FILTERS);
            search.current?.focus();
          }}
        >
          {m.history.clear}
        </button>
      )}
    </form>
  );
}
