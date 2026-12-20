import type { Conversation } from "../api";
import { Icon, type IconName } from "../components/ui/Icon";
import { Notice } from "../components/ui/Notice";
import { errorText } from "../errorText";
import { useI18n } from "../i18n";

/** Dates and durations as the reader's language writes them. */
export function useFormat() {
  const { formats } = useI18n();
  const unit = (value: number, name: "hour" | "minute" | "second") =>
    new Intl.NumberFormat(formats, { style: "unit", unit: name, unitDisplay: "short" }).format(
      value,
    );
  return {
    when: (iso: string) =>
      new Date(iso).toLocaleString(formats, { dateStyle: "medium", timeStyle: "short" }),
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

export function Failure({ error, retry }: { error: unknown; retry?: () => void }) {
  const { m } = useI18n();
  return (
    <Notice tone="problem" action={retry && { label: m.notices.tryAgain, run: retry }}>
      {errorText(error, m)}
    </Notice>
  );
}

/** The shape of what is coming. The words for it are in the page's status line. */
export function Loading({ cards }: { cards: number }) {
  const { m } = useI18n();
  return (
    <div className="cards">
      <span className="sr-only">{m.account.loading}</span>
      {Array.from({ length: cards }, (_, n) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: identical placeholders
        <div key={n} className="card" aria-hidden="true">
          <div className="skeleton w-2/3" />
          <div className="skeleton w-1/2" />
          <div className="skeleton w-full" />
          <div className="skeleton mb-3 w-5/6" />
        </div>
      ))}
    </div>
  );
}

const CHANNEL_ICONS: Record<Conversation["channel"], IconName> = {
  talk: "people",
  server: "computer",
  phone: "phone",
};

export function TalkFacts({ talk }: { talk: Conversation }) {
  const { m } = useI18n();
  const { when, duration } = useFormat();
  return (
    <p className="talk-facts">
      <time dateTime={talk.started_at}>{when(talk.started_at)}</time>
      <span>
        <span className="sr-only">{m.history.duration}: </span>
        {duration(talk.started_at, talk.ended_at)}
      </span>
      <span>{m.summary.turns(talk.turns)}</span>
      <span className="with-icon">
        <Icon name={CHANNEL_ICONS[talk.channel]} />
        {m.history[talk.channel]}
      </span>
    </p>
  );
}
