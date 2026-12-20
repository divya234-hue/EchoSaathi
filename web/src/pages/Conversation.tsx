import { useCallback, useEffect, useState } from "react";
import { api, type ConversationDetail } from "../api";
import { Page } from "../components/Page";
import { ConfirmDialog } from "../components/ui/Dialog";
import { Icon } from "../components/ui/Icon";
import { useI18n } from "../i18n";
import { Failure, Loading, TalkFacts } from "./parts";

/** One saved conversation, to read or delete. */
export function ConversationPage({ id }: { id: string }) {
  const { m } = useI18n();
  const [talk, setTalk] = useState<ConversationDetail | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [asking, setAsking] = useState(false);

  const load = useCallback(() => {
    setError(null);
    api.conversation(id).then(setTalk, setError);
  }, [id]);
  useEffect(load, [load]);

  return (
    <Page
      title={m.history.conversation}
      above={
        <a className="link" href="#/dashboard">
          <Icon name="back" />
          {m.history.back}
        </a>
      }
    >
      {error !== null && <Failure error={error} retry={load} />}
      {!talk && error === null && <Loading cards={1} />}
      {talk && (
        <article className="reading stack">
          <div className="panel">
            {talk.summary && <h2 className="heading">{talk.summary.who}</h2>}
            <TalkFacts talk={talk} />
            {talk.summary && (
              <dl className="facts mb-0 border-b-0 pb-0">
                {(["agreed", "next"] as const).map((part) => (
                  <div key={part}>
                    <dt>{m.summary[part]}</dt>
                    <dd>{talk.summary?.[part]}</dd>
                  </div>
                ))}
              </dl>
            )}
          </div>
          <h2 className="heading">{m.history.transcript}</h2>
          <ul className="turns">
            {talk.messages.map((line, index) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: a saved transcript never reorders
              <li key={index} className={`turn turn-${line.speaker}`}>
                <span
                  className={
                    talk.messages[index - 1]?.speaker === line.speaker ? "sr-only" : "turn-who"
                  }
                >
                  {line.speaker === "me" ? m.history.me : m.history.caller}
                </span>
                <div className={`bubble bubble-${line.speaker}`}>
                  <p className="bubble-text" lang={line.lang ?? undefined}>
                    {line.text}
                  </p>
                </div>
              </li>
            ))}
          </ul>
          <button
            type="button"
            className="btn btn-danger self-start"
            onClick={() => setAsking(true)}
          >
            <Icon name="trash" />
            {m.history.delete}
          </button>
        </article>
      )}
      {asking && (
        <ConfirmDialog
          title={m.history.confirmDelete}
          confirm={m.history.delete}
          onClose={() => setAsking(false)}
          onConfirm={async () => {
            await api.deleteConversation(id);
            location.hash = "#/dashboard";
          }}
        />
      )}
    </Page>
  );
}
