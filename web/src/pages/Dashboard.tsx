import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type Conversation,
  type ConversationDetail,
  type Filters,
  type Page,
  type PhoneCall,
  type User,
} from "../api";
import { Sheet } from "../components/Sheet";
import { errorText } from "../errorText";
import { useI18n } from "../i18n";

const TYPING_PAUSE_MS = 300;
const NO_FILTERS: Filters = { q: "", from: "", to: "" };

/** The signed-in user's saved conversations: find, read and delete them. */
export function Dashboard({ user, id }: { user: User; id?: string }) {
  const { m } = useI18n();
  // Held here so that reading one conversation does not lose the search.
  const [filters, setFilters] = useState(NO_FILTERS);
  const [page, setPage] = useState(0);
  return (
    // A new key moves focus to the heading, as a real page change would.
    <Sheet key={id ?? "list"} title={id ? m.history.conversation : m.history.title} wide>
      {id ? (
        <Detail id={id} />
      ) : (
        <Overview
          user={user}
          filters={filters}
          page={page}
          onFilters={(next) => {
            setFilters(next);
            setPage(0);
          }}
          onPage={setPage}
        />
      )}
    </Sheet>
  );
}

function useFormat() {
  const { locale } = useI18n();
  const unit = (value: number, name: "hour" | "minute" | "second") =>
    new Intl.NumberFormat(locale, { style: "unit", unit: name, unitDisplay: "short" }).format(
      value,
    );
  return {
    when: (iso: string) =>
      new Date(iso).toLocaleString(locale, { dateStyle: "medium", timeStyle: "short" }),
    duration: (from: string, to: string) => {
      const seconds = Math.max(0, Math.round((Date.parse(to) - Date.parse(from)) / 1000));
      if (seconds < 60) return unit(seconds, "second");
      const minutes = Math.round(seconds / 60);
      if (minutes < 60) return unit(minutes, "minute");
      const rest = minutes % 60;
      const hours = unit(Math.floor(minutes / 60), "hour");
      return rest ? `${hours} ${unit(rest, "minute")}` : hours;
    },
  };
}

function Failure({ error, retry }: { error: unknown; retry?: () => void }) {
  const { m } = useI18n();
  return (
    <div role="alert">
      <p className="form-error">{errorText(error, m)}</p>
      {retry && (
        <button type="button" className="link" onClick={retry}>
          {m.notices.tryAgain}
        </button>
      )}
    </div>
  );
}

function Overview({
  user,
  filters,
  page,
  onFilters,
  onPage,
}: {
  user: User;
  filters: Filters;
  page: number;
  onFilters: (filters: Filters) => void;
  onPage: (page: number) => void;
}) {
  const { m } = useI18n();
  const [found, setFound] = useState<Page<Conversation> | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [deleteError, setDeleteError] = useState<unknown>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [deleted, setDeleted] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const results = useRef<HTMLHeadingElement>(null);

  const filtering = Boolean(filters.q.trim() || filters.from || filters.to);
  // ISO dates sort as text.
  const backwards = Boolean(filters.from && filters.to && filters.from > filters.to);

  // biome-ignore lint/correctness/useExhaustiveDependencies: `attempt` repeats the same request
  useEffect(() => {
    if (backwards) {
      setBusy(false);
      return;
    }
    // Only the latest question's answer may be shown, whatever order they arrive in.
    let current = true;
    setBusy(true);
    setError(null);
    api
      .conversations(page, filters)
      .then((next) => {
        if (!current) return;
        const last = Math.max(0, Math.ceil(next.total / next.limit) - 1);
        if (page > last) onPage(last); // the last row of the last page was deleted
        else setFound(next);
      })
      .catch((reason) => current && setError(reason))
      .finally(() => current && setBusy(false));
    return () => {
      current = false;
    };
  }, [filters, page, attempt, backwards]);

  const remove = async (id: string) => {
    if (!window.confirm(m.history.confirmDelete)) return;
    setDeleting(id);
    setDeleted(false);
    setDeleteError(null);
    try {
      await api.deleteConversation(id);
      setDeleted(true);
      setAttempt((n) => n + 1);
      results.current?.focus(); // the button that had focus is about to disappear
    } catch (reason) {
      setDeleteError(reason);
    } finally {
      setDeleting(null);
    }
  };

  const pages = found ? Math.max(1, Math.ceil(found.total / found.limit)) : 1;
  const shown = found ? found.offset / found.limit : 0; // not `page`, which may be loading
  const items = error === null && !backwards ? (found?.items ?? []) : [];

  return (
    <>
      <section className="notice-card" aria-label={m.settings.saveHistory}>
        <p>{user.save_history ? m.history.on : m.history.off}</p>
        <a className="link" href="#/settings">
          {m.history.openSettings}
        </a>
      </section>

      <FilterForm
        filters={filters}
        filtering={filtering}
        backwards={backwards}
        onChange={(next) => {
          setDeleted(false);
          onFilters(next);
        }}
      />

      <section aria-labelledby="results-title" aria-busy={busy}>
        <h2 id="results-title" ref={results} tabIndex={-1} className="section-title">
          {m.history.saved}
        </h2>
        <p role="status" className="status-line">
          {deleted && `${m.history.deleted} `}
          {busy
            ? m.account.loading
            : found && error === null && !backwards && m.history.found(found.total)}
        </p>
        {deleteError !== null && <Failure error={deleteError} />}
        {error !== null && <Failure error={error} retry={() => setAttempt((n) => n + 1)} />}

        {found && !busy && error === null && !backwards && found.total === 0 && (
          <p className="empty-body">{filtering ? m.history.noMatch : m.history.empty}</p>
        )}
        <ul className="cards">
          {items.map((talk) => (
            <TalkCard
              key={talk.id}
              talk={talk}
              busy={deleting === talk.id}
              onDelete={() => void remove(talk.id)}
            />
          ))}
        </ul>
        {items.length > 0 && pages > 1 && (
          <nav className="pager" aria-label={m.history.pages}>
            <PageButton disabled={page === 0 || busy} onClick={() => onPage(page - 1)}>
              {m.history.previous}
            </PageButton>
            <span>{m.history.page(shown + 1, pages)}</span>
            <PageButton disabled={page + 1 >= pages || busy} onClick={() => onPage(page + 1)}>
              {m.history.next}
            </PageButton>
          </nav>
        )}
      </section>

      <div hidden={filtering}>
        <PhoneCalls />
      </div>
    </>
  );
}

/** Stays focusable when there is nowhere to go, so keyboard users keep their place. */
function PageButton({
  disabled,
  onClick,
  children,
}: {
  disabled: boolean;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      className="btn-quiet"
      aria-disabled={disabled}
      onClick={() => {
        if (!disabled) onClick();
      }}
    >
      {children}
    </button>
  );
}

function FilterForm({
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
  const [text, setText] = useState(filters.q);
  const search = useRef<HTMLInputElement>(null);

  // Any other change sends the text too, and restarts this with nothing left to send.
  useEffect(() => {
    if (text === filters.q) return;
    const timer = window.setTimeout(() => onChange({ ...filters, q: text }), TYPING_PAUSE_MS);
    return () => window.clearTimeout(timer);
  }, [text, filters, onChange]);

  return (
    <form
      role="search"
      className="filters"
      onSubmit={(event) => {
        event.preventDefault();
        if (text !== filters.q) onChange({ ...filters, q: text });
      }}
    >
      <label className="field filters-text">
        {m.history.search}
        <input
          ref={search}
          className="composer-input"
          type="search"
          maxLength={100}
          autoComplete="off"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
      </label>
      {(["from", "to"] as const).map((end) => (
        <label key={end} className="field">
          {m.history[end]}
          <input
            className="composer-input"
            type="date"
            value={filters[end]}
            aria-invalid={backwards}
            aria-describedby={backwards ? "date-error" : undefined}
            onChange={(e) => onChange({ ...filters, q: text, [end]: e.target.value })}
          />
        </label>
      ))}
      {backwards && (
        <p id="date-error" role="alert" className="form-error filters-wide">
          {m.history.badDates}
        </p>
      )}
      {(filtering || text) && (
        <button
          type="button"
          className="link filters-wide"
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

function TalkCard({
  talk,
  busy,
  onDelete,
}: {
  talk: Conversation;
  busy: boolean;
  onDelete: () => void;
}) {
  const { m } = useI18n();
  const { when } = useFormat();
  const title = `talk-${talk.id}`;
  return (
    <li className="card">
      <h3 className="card-title">
        <a id={title} href={`#/dashboard/${talk.id}`}>
          {talk.summary?.who || when(talk.started_at)}
        </a>
      </h3>
      <Facts talk={talk} />
      {talk.summary && (
        <dl className="card-summary">
          <dt className="summary-label">{m.summary.agreed}</dt>
          <dd>{talk.summary.agreed}</dd>
          <dt className="summary-label">{m.summary.next}</dt>
          <dd>{talk.summary.next}</dd>
        </dl>
      )}
      <button
        type="button"
        className="link card-delete"
        aria-describedby={title}
        disabled={busy}
        onClick={onDelete}
      >
        {m.history.delete}
      </button>
    </li>
  );
}

function Facts({ talk }: { talk: Conversation }) {
  const { m } = useI18n();
  const { when, duration } = useFormat();
  return (
    <p className="card-facts">
      <time dateTime={talk.started_at}>{when(talk.started_at)}</time>
      {" · "}
      <span>
        <span className="sr-only">{m.history.duration}: </span>
        {duration(talk.started_at, talk.ended_at)}
      </span>
      {" · "}
      <span>{m.history[talk.channel]}</span>
      {" · "}
      <span>{m.summary.turns(talk.turns)}</span>
    </p>
  );
}

function PhoneCalls() {
  const { m } = useI18n();
  const { when, duration } = useFormat();
  const [items, setItems] = useState<PhoneCall[]>([]);
  const [total, setTotal] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const more = useCallback(async (offset: number) => {
    setBusy(true);
    setError(null);
    try {
      const page = await api.phoneCalls(offset);
      setTotal(page.total);
      setItems((previous) => {
        const kept = offset === 0 ? [] : previous;
        // A call that ended meanwhile shifts the pages, so a row can come twice.
        const known = new Set(kept.map((call) => call.id));
        return [...kept, ...page.items.filter((call) => !known.has(call.id))];
      });
    } catch (reason) {
      setError(reason);
    } finally {
      setBusy(false);
    }
  }, []);
  useEffect(() => void more(0), [more]);

  if (total === 0 && error === null) return null; // most people have no phone line
  return (
    <section aria-labelledby="calls-title">
      <h2 id="calls-title" className="section-title">
        {m.history.phoneCalls}
      </h2>
      <ul className="rows">
        {items.map((call) => (
          <li key={call.id} className="row">
            <span>{call.caller_masked}</span>
            <small>
              {when(call.started_at)} · {duration(call.started_at, call.ended_at)}
            </small>
          </li>
        ))}
      </ul>
      {error !== null && <Failure error={error} retry={() => void more(items.length)} />}
      {error === null && items.length < total && (
        <button
          type="button"
          className="link"
          disabled={busy}
          onClick={() => void more(items.length)}
        >
          {m.history.more}
        </button>
      )}
    </section>
  );
}

function Detail({ id }: { id: string }) {
  const { m } = useI18n();
  const [talk, setTalk] = useState<ConversationDetail | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    setError(null);
    api.conversation(id).then(setTalk, setError);
  }, [id]);
  useEffect(load, [load]);

  const remove = async () => {
    if (!window.confirm(m.history.confirmDelete)) return;
    setBusy(true);
    setError(null);
    try {
      await api.deleteConversation(id);
      location.hash = "#/dashboard";
    } catch (reason) {
      setError(reason);
      setBusy(false);
    }
  };

  return (
    <>
      <a className="link" href="#/dashboard">
        ← {m.history.back}
      </a>
      {error !== null && <Failure error={error} retry={talk ? undefined : load} />}
      {!talk && error === null && (
        <p role="status" className="status-line">
          {m.account.loading}
        </p>
      )}
      {talk && (
        <article className="reading">
          {talk.summary && <h2 className="card-title">{talk.summary.who}</h2>}
          <Facts talk={talk} />
          {talk.summary && (
            <dl className="summary-card my-4">
              {(["agreed", "next"] as const).map((part) => (
                <div key={part} className="summary-row">
                  <dt className="summary-label">{m.summary[part]}</dt>
                  <dd className="summary-value summary-full">{talk.summary?.[part]}</dd>
                </div>
              ))}
            </dl>
          )}
          <h2 className="section-title">{m.history.transcript}</h2>
          <ul className="turns">
            {talk.messages.map((line, index) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: a saved transcript never reorders
              <li key={index} className={`bubble bubble-${line.speaker}`}>
                <span className="sr-only">
                  {line.speaker === "me" ? m.history.me : m.history.caller}:{" "}
                </span>
                <p className="bubble-text" lang={line.lang ?? undefined}>
                  {line.text}
                </p>
              </li>
            ))}
          </ul>
          <button
            type="button"
            className="btn-primary btn-danger mt-5"
            disabled={busy}
            onClick={remove}
          >
            {m.history.delete}
          </button>
        </article>
      )}
    </>
  );
}
