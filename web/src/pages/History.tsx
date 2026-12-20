import { useCallback, useEffect, useState } from "react";
import {
  api,
  type Conversation,
  type ConversationDetail,
  type Page,
  type PhoneCall,
  type User,
} from "../api";
import { Sheet } from "../components/Sheet";
import { errorText } from "../errorText";
import { useI18n } from "../i18n";

export function History({ user, id }: { user: User; id?: string }) {
  const { m } = useI18n();
  return (
    <Sheet title={m.history.title}>
      {id ? <Detail key={id} id={id} /> : <Lists user={user} />}
    </Sheet>
  );
}

function useWhen() {
  const { locale } = useI18n();
  return (iso: string) =>
    new Date(iso).toLocaleString(locale, { dateStyle: "medium", timeStyle: "short" });
}

function Failure({ error, retry }: { error: unknown; retry: () => void }) {
  const { m } = useI18n();
  return (
    <div role="alert">
      <p className="form-error">{errorText(error, m)}</p>
      <button type="button" className="link" onClick={retry}>
        {m.notices.tryAgain}
      </button>
    </div>
  );
}

type List<T> = {
  items: T[] | null;
  total: number;
  busy: boolean;
  error: unknown;
  more: (offset: number) => Promise<void>;
};

/** Pages of a list, appended as the user asks for more. */
function useList<T extends { id: string }>(load: (offset: number) => Promise<Page<T>>): List<T> {
  const [items, setItems] = useState<T[] | null>(null);
  const [total, setTotal] = useState(0);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState<unknown>(null);

  const more = useCallback(
    async (offset: number) => {
      setBusy(true);
      setError(null);
      try {
        const page = await load(offset);
        setTotal(page.total);
        setItems((previous) => {
          const kept = offset === 0 ? [] : (previous ?? []);
          // A call saved meanwhile shifts the pages, so a row can come twice.
          const known = new Set(kept.map((item) => item.id));
          return [...kept, ...page.items.filter((item) => !known.has(item.id))];
        });
      } catch (reason) {
        setError(reason);
      } finally {
        setBusy(false);
      }
    },
    [load],
  );
  useEffect(() => {
    void more(0);
  }, [more]);
  return { items, total, busy, error, more };
}

function More<T>({ list }: { list: List<T> }) {
  const { m } = useI18n();
  const loaded = list.items?.length ?? 0;
  if (list.error) return <Failure error={list.error} retry={() => void list.more(loaded)} />;
  if (list.busy) return <p className="summary-note">{m.account.loading}</p>;
  if (loaded >= list.total) return null;
  return (
    <button type="button" className="link" onClick={() => void list.more(loaded)}>
      {m.history.more}
    </button>
  );
}

function Lists({ user }: { user: User }) {
  const { m } = useI18n();
  const when = useWhen();
  const talks = useList<Conversation>(api.conversations);
  const calls = useList<PhoneCall>(api.phoneCalls);

  return (
    <>
      {!user.save_history && (
        <p className="summary-note mb-3">
          {m.history.off}{" "}
          <a className="link" href="#/settings">
            {m.history.openSettings}
          </a>
        </p>
      )}
      {talks.items?.length === 0 && user.save_history && (
        <p className="empty-body">{m.history.empty}</p>
      )}
      <ul className="rows">
        {talks.items?.map((talk) => (
          <li key={talk.id}>
            <a className="row" href={`#/history/${talk.id}`}>
              <span>{talk.summary?.who || when(talk.started_at)}</span>
              <small>
                {when(talk.started_at)} · {m.history[talk.channel]} · {m.summary.turns(talk.turns)}
              </small>
            </a>
          </li>
        ))}
      </ul>
      <More list={talks} />

      {calls.items && calls.items.length > 0 && (
        <h2 className="empty-title mt-6 mb-3">{m.history.phoneCalls}</h2>
      )}
      <ul className="rows">
        {calls.items?.map((call) => (
          <li key={call.id} className="row">
            <span>{call.caller_masked}</span>
            <small>{when(call.started_at)}</small>
          </li>
        ))}
      </ul>
      {(calls.error !== null || calls.total > 0) && <More list={calls} />}
    </>
  );
}

function Detail({ id }: { id: string }) {
  const { m } = useI18n();
  const when = useWhen();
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
    try {
      await api.deleteConversation(id);
      location.hash = "#/history";
    } catch (reason) {
      setError(reason);
      setBusy(false);
    }
  };

  return (
    <>
      <a className="link" href="#/history">
        ← {m.history.back}
      </a>
      {error !== null && <Failure error={error} retry={load} />}
      {!talk && error === null && <p className="summary-note">{m.account.loading}</p>}
      {talk && (
        <>
          <p className="summary-meta my-3">{when(talk.started_at)}</p>
          {talk.summary && (
            <dl className="summary-card mb-4">
              <div className="summary-row">
                <dt className="summary-label">{m.summary.agreed}</dt>
                <dd className="summary-value">{talk.summary.agreed}</dd>
              </div>
              <div className="summary-row">
                <dt className="summary-label">{m.summary.next}</dt>
                <dd className="summary-value">{talk.summary.next}</dd>
              </div>
            </dl>
          )}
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
          <button type="button" className="link mt-5" disabled={busy} onClick={remove}>
            {m.history.delete}
          </button>
        </>
      )}
    </>
  );
}
