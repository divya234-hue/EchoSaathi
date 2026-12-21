/**
 * Turns the metrics API's answers into what the page shows. Only series and fields
 * the server sends are read. `null` always means "not known", so the page can say so
 * instead of printing a zero.
 */
import type {
  MetricGroup,
  MetricSeriesSummary,
  MetricsMeta,
  MetricsOverview,
  MetricsPersistence,
} from "../../api";

/** Saving normally trails by 2–3 minutes (DEPLOYMENT.md, "Durability"). */
export const SAVING_BEHIND_MINUTES = 5;

export const PROVIDERS = ["stt", "tts", "exotel", "llm.suggest", "llm.summary", "llm.translate"];
export const PROVIDER_OUTCOMES = ["ok", "cached", "failed", "timeout", "gave_up", "skipped"];
/** Outcomes where the provider was asked and did not deliver. */
export const FAILED_OUTCOMES = ["failed", "timeout", "gave_up"];
export const SERVED_OUTCOMES = ["ok", "cached"];
export const LLM_PURPOSES = ["suggest", "summary", "translate"];
export const LLM_FAILED = ["failed", "timeout"];
export const WS_OUTCOMES = ["normal", "server", "abnormal"];

export function find(overview: MetricsOverview, name: string): MetricSeriesSummary | undefined {
  return overview.series.find((series) => series.name === name);
}

/** Counts added up over the groups that match; null when the series is missing. */
export function total(
  series: MetricSeriesSummary | undefined,
  match: (group: MetricGroup) => boolean = () => true,
): number | null {
  if (!series) return null;
  return series.groups.filter(match).reduce((sum, group) => sum + (group.count ?? 0), 0);
}

export const inList = (values: string[], key: "a" | "b" = "b") => (group: MetricGroup) =>
  values.includes(group[key]);

/** Highest level a gauge reached in the window; null when it was never sampled. */
export function peak(series: MetricSeriesSummary | undefined): number | null {
  const peaks = (series?.groups ?? [])
    .map((group) => group.peak)
    .filter((value): value is number => typeof value === "number");
  return peaks.length ? Math.max(...peaks) : null;
}

export type ProviderRow = {
  provider: string;
  counts: Record<string, number>;
  total: number;
  failed: number;
};

export function providerRows(overview: MetricsOverview): ProviderRow[] | null {
  const series = find(overview, "provider_requests");
  if (!series) return null;
  return PROVIDERS.map((provider) => {
    const counts: Record<string, number> = {};
    for (const outcome of PROVIDER_OUTCOMES)
      counts[outcome] = total(series, (g) => g.a === provider && g.b === outcome) ?? 0;
    const all = total(series, (g) => g.a === provider) ?? 0;
    const failed = FAILED_OUTCOMES.reduce((sum, outcome) => sum + counts[outcome], 0);
    return { provider, counts, total: all, failed };
  });
}

export type TimingRow = { key: string; label: string; series: string } & MetricGroup;

const TIMINGS: { name: string; label: string }[] = [
  { name: "stt_reported_latency", label: "Speech-to-text latency (reported by Prisma)" },
  { name: "tts_first_audio", label: "Speech first audio, uncached" },
  { name: "reply_wait", label: "Reply queue wait" },
  { name: "suggestion_latency", label: "Transcript to suggestions" },
];

/** One row per group the server measured. An empty series still gets a row. */
export function timingRows(overview: MetricsOverview): TimingRow[] {
  const rows: TimingRow[] = [];
  for (const { name, label } of TIMINGS) {
    const series = find(overview, name);
    if (!series) continue;
    const group = series.groups[0] ?? { a: "", b: "", count: 0 };
    rows.push({ key: name, label, series: name, ...group });
  }
  return rows;
}

/** Language model latency by purpose and outcome, in a fixed order. */
export function llmRows(overview: MetricsOverview): TimingRow[] {
  const series = find(overview, "llm_latency");
  if (!series) return [];
  return LLM_PURPOSES.flatMap((purpose) => {
    const groups = series.groups.filter((group) => group.a === purpose);
    if (groups.length === 0)
      return [{ key: purpose, label: purpose, series: "llm_latency", a: purpose, b: "", count: 0 }];
    return groups.map((group) => ({
      key: `${purpose}-${group.b}`,
      label: `${purpose} (${group.b})`,
      series: "llm_latency",
      ...group,
    }));
  });
}

export type Warning = { tone: "problem" | "info"; text: string };

/** Whole minutes from `earlier` to `later`, both ISO times. */
export function minutesBetween(earlier: string, later: string): number {
  return Math.max(0, Math.floor((Date.parse(later) - Date.parse(earlier)) / 60_000));
}

/**
 * Saving looks stuck: the server has a database, but nothing was saved for longer
 * than saving normally trails. Measured against the server's own clock.
 */
export function savingStale(meta: MetricsMeta, saving: MetricsPersistence | undefined): boolean {
  if (!saving?.database) return false;
  const since = saving.last_saved_at ?? saving.process_started_at;
  return minutesBetween(since, meta.generated_at) > SAVING_BEHIND_MINUTES;
}

/** What the server says about how complete these figures are. */
export function warnings(meta: MetricsMeta, saving?: MetricsPersistence): Warning[] {
  const found: Warning[] = [];
  if (saving && savingStale(meta, saving))
    found.push({
      tone: "problem",
      text: saving.last_saved_at
        ? `No metrics have been saved for ${count(minutesBetween(saving.last_saved_at, meta.generated_at), "minute")}. Saving may be stuck; see "Metrics saving" below.`
        : `No metrics have been saved since the server started ${count(minutesBetween(saving.process_started_at, meta.generated_at), "minute")} ago. Saving may be stuck; see "Metrics saving" below.`,
    });
  if (meta.dropped_minutes > 0)
    found.push({
      tone: "problem",
      text: `${count(meta.dropped_minutes, "minute")} of measurements were dropped since the server started, because the database was unavailable for over 12 hours. Totals that include that time are too low.`,
    });
  if (meta.unsaved_minutes > SAVING_BEHIND_MINUTES)
    found.push({
      tone: "problem",
      text: `Saving is behind: ${count(meta.unsaved_minutes, "minute")} are held only in the server's memory. They are included here, but a restart would lose them.`,
    });
  return found;
}

const numbers = new Intl.NumberFormat("en");

export function count(value: number, unit: string): string {
  return `${numbers.format(value)} ${unit}${value === 1 ? "" : "s"}`;
}

export function number(value: number | null | undefined): string {
  return typeof value === "number" ? numbers.format(value) : "–";
}

export function ms(value: number | null | undefined): string {
  if (typeof value !== "number") return "–";
  if (value < 1000) return `${numbers.format(Math.round(value))} ms`;
  return `${(value / 1000).toFixed(value < 10_000 ? 2 : 1)} s`;
}

export function share(part: number, whole: number): string {
  if (whole <= 0) return "–";
  const percent = (part / whole) * 100;
  return `${percent > 0 && percent < 0.1 ? "<0.1" : percent.toFixed(percent < 10 ? 1 : 0)}%`;
}

export function clock(iso: string, withDate = false): string {
  return new Date(iso).toLocaleString("en", {
    ...(withDate ? { month: "short", day: "numeric" } : {}),
    hour: "2-digit",
    minute: "2-digit",
  });
}
