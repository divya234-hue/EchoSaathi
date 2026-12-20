import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type Conversation,
  type Filters,
  type Page as ResultPage,
  type PhoneCall,
  type User,
} from "../api";
import { Mascot } from "../components/Mascot";
import { Page } from "../components/Page";
import { ConfirmDialog } from "../components/ui/Dialog";
import { Icon } from "../components/ui/Icon";
import { Notice } from "../components/ui/Notice";
import { useI18n } from "../i18n";
import { ConversationPage } from "./Conversation";
import { FilterForm, NO_FILTERS } from "./FilterForm";
import { Failure, Loading, TalkFacts, useFormat } from "./parts";

/** The signed-in user's saved conversations: find, read and delete them. */
export function Dashboard({ user, id }: { user: User; id?: string }) {
  const { m } = useI18n();
  // Held here so that reading one conversation does not lose the search.
  const [filters, setFilters] = useState(NO_FILTERS);
  const [page, setPage] = useState(0);
  const search = useCallback((next: Filters) => {
    setFilters(next);
    setPage(0);
  }, []);

  if (id) return <ConversationPage key={id} id={id} />;
  return (
    <Page title={m.history.title}>
      <Overview user={user} filters={filters} page={page} onFilters={search} onPage={setPage} />
    </Page>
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
  const [found, setFound] = useState<ResultPage<Conversation> | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [asking, setAsking] = useState<string | null>(null);
  const [deleted, setDeleted] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const results = useRef<HTMLHeadingElement>(null);
  /** A new page was asked for, so show its first row rather than its last. */
  const turning = useRef(false);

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

  // biome-ignore lint/correctness/useExhaustiveDependencies: runs when new results are shown
  useEffect(() => {
    if (!turning.current) return;
    turning.current = false;
    results.current?.scrollIntoView({ block: "start" });
  }, [found]);

  const usable = error === null && !backwards;
  const items = usable ? (found?.items ?? []) : [];
  const turnTo = (next: number) => {
    turning.current = true;
    onPage(next);
  };

  return (
    <>
      <Notice action={{ label: m.history.openSettings, href: "#/settings" }}>
        {user.save_history ? m.history.on : m.history.off}
      </Notice>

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
        <div className="results-head">
          <h2 id="results-title" ref={results} tabIndex={-1} className="heading">
            {m.history.saved}
          </h2>
          <p role="status" className="small">
            {deleted && `${m.history.deleted} `}
            {busy ? m.account.loading : found && usable && m.history.found(found.total)}
          </p>
        </div>
        {error !== null && <Failure error={error} retry={() => setAttempt((n) => n + 1)} />}
        {busy && !found && <Loading cards={3} />}
        {found && !busy && usable && found.total === 0 && (
          <Nothing filtering={filtering} saving={user.save_history} />
        )}
        <ul className="cards">
          {items.map((talk) => (
            <TalkCard key={talk.id} talk={talk} onDelete={() => setAsking(talk.id)} />
          ))}
        </ul>
        {found && items.length > 0 && found.total > found.limit && (
          <Pager found={found} page={page} busy={busy} onPage={turnTo} />
        )}
      </section>

      <div hidden={filtering}>
        <PhoneCalls />
      </div>

      {asking && (
        <ConfirmDialog
          title={m.history.confirmDelete}
          confirm={m.history.delete}
          onClose={() => setAsking(null)}
          onConfirm={async () => {
            await api.deleteConversation(asking);
            setAsking(null);
            setDeleted(true);
            setAttempt((n) => n + 1);
            // The button that asked is about to disappear with its card.
            window.setTimeout(() => results.current?.focus());
          }}
        />
      )}
    </>
  );
}

/** Says why there is nothing here, and what would change that. */
function Nothing({ filtering, saving }: { filtering: boolean; saving: boolean }) {
  const { m } = useI18n();
  if (filtering)
    return (
      <div className="nothing">
        <Mascot state="unsure" size={84} />
        <p className="note">{m.history.noMatch}</p>
      </div>
    );
  return (
    <div className="nothing">
      <Mascot size={84} />
      <p className="heading">{m.history.empty}</p>
      <p className="note">{saving ? m.history.emptyHint : m.history.offHint}</p>
      {saving && (
        <a className="btn" href="#/">
          {m.history.start}
        </a>
      )}
    </div>
  );
}

/** The first, the last, and the pages around this one; null is a gap between them. */
export function pageNumbers(current: number, count: number): (number | null)[] {
  const shown = [...new Set([0, current - 1, current, current + 1, count - 1])]
    .filter((page) => page >= 0 && page < count)
    .sort((a, b) => a - b);
  return shown.flatMap((page, index) =>
    index > 0 && page - shown[index - 1] > 1 ? [null, page] : [page],
  );
}

function Pager({
  found,
  page,
  busy,
  onPage,
}: {
  found: ResultPage<Conversation>;
  page: number;
  busy: boolean;
  onPage: (page: number) => void;
}) {
  const { m } = useI18n();
  const pages = Math.ceil(found.total / found.limit);
  const shown = found.offset / found.limit; // not `page`, which may be loading
  const last = Math.min(found.offset + found.items.length, found.total);
  return (
    <nav className="pager" aria-label={m.history.pages}>
      <PageButton disabled={page === 0 || busy} onClick={() => onPage(page - 1)}>
        {m.history.previous}
      </PageButton>
      <div className="pager-numbers">
        {pageNumbers(shown, pages).map((number, index) =>
          number === null ? (
            // biome-ignore lint/suspicious/noArrayIndexKey: at most two gaps, in fixed places
            <span key={`gap-${index}`}>…</span>
          ) : (
            <button
              key={number}
              type="button"
              className="btn"
              aria-label={m.history.page(number + 1, pages)}
              aria-current={number === shown ? "page" : undefined}
              onClick={() => !busy && number !== shown && onPage(number)}
            >
              {number + 1}
            </button>
          ),
        )}
      </div>
      <p className="small text-center">
        <span>{m.history.page(shown + 1, pages)}</span>
        <br />
        <span>{m.history.range(found.offset + 1, last, found.total)}</span>
      </p>
      <PageButton disabled={page + 1 >= pages || busy} onClick={() => onPage(page + 1)}>
        {m.history.next}
      </PageButton>
    </nav>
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
      className="btn"
      aria-disabled={disabled}
      onClick={() => {
        if (!disabled) onClick();
      }}
    >
      {children}
    </button>
  );
}

function TalkCard({ talk, onDelete }: { talk: Conversation; onDelete: () => void }) {
  const { m } = useI18n();
  const { when } = useFormat();
  const title = `talk-${talk.id}`;
  return (
    <li className="card">
      <h3 className="heading">
        <a id={title} className="card-link" href={`#/dashboard/${talk.id}`}>
          {talk.summary?.who || when(talk.started_at)}
        </a>
      </h3>
      <TalkFacts talk={talk} />
      {talk.summary && (
        <dl>
          <dt>{m.summary.agreed}</dt>
          <dd>{talk.summary.agreed}</dd>
          <dt>{m.summary.next}</dt>
          <dd>{talk.summary.next}</dd>
        </dl>
      )}
      <div className="card-foot">
        <button
          type="button"
          className="link card-delete ml-auto"
          aria-describedby={title}
          onClick={onDelete}
        >
          <Icon name="trash" />
          {m.history.delete}
        </button>
      </div>
    </li>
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
      <div className="results-head">
        <h2 id="calls-title" className="heading">
          {m.history.phoneCalls}
        </h2>
      </div>
      {items.length > 0 && (
        <ul className="rows">
          {items.map((call) => (
            <li key={call.id} className="row">
              <span className="with-icon">
                <Icon name="phone" />
                {call.caller_masked}
              </span>
              <span className="talk-facts">
                <time dateTime={call.started_at}>{when(call.started_at)}</time>
                <span>{duration(call.started_at, call.ended_at)}</span>
              </span>
            </li>
          ))}
        </ul>
      )}
      {error !== null && <Failure error={error} retry={() => void more(items.length)} />}
      {error === null && items.length < total && (
        <button
          type="button"
          className="btn mt-3"
          aria-disabled={busy}
          onClick={() => !busy && void more(items.length)}
        >
          {m.history.more}
        </button>
      )}
    </section>
  );
}
