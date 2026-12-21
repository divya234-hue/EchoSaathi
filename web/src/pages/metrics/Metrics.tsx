import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  api,
  METRIC_WINDOWS,
  type MetricSeries,
  type MetricsOverview,
  type MetricWindow,
  type User,
} from "../../api";
import { Page } from "../../components/Page";
import { Icon } from "../../components/ui/Icon";
import { Notice } from "../../components/ui/Notice";
import { useI18n } from "../../i18n";
import { type ChartPoint, LineChart, type SeriesRequest, type SeriesState, useSeries } from "./Chart";
import {
  backlog,
  clock,
  count,
  FAILED_OUTCOMES,
  find,
  inList,
  LLM_FAILED,
  llmRows,
  minutesBetween,
  ms,
  number,
  PROVIDERS,
  peak,
  providerRows,
  SAVING_BEHIND_MINUTES,
  savingStale,
  SERVED_OUTCOMES,
  share,
  type TimingRow,
  timingRows,
  total,
  WS_OUTCOMES,
  warnings,
} from "./read";

/*
 * The engineering metrics dashboard. It is written in English only: it is a tool
 * for the people who run the server, and its terms come from the server's own
 * series. Hiding it from other roles is a convenience; the server refuses them.
 */

const WINDOW_NAMES: Record<MetricWindow, string> = {
  "1h": "1 hour",
  "6h": "6 hours",
  "24h": "24 hours",
  "7d": "7 days",
  "14d": "14 days",
};

const REFRESH_MS = 60_000;

export function Metrics({ user }: { user: User }) {
  const { m } = useI18n();
  if (user.role !== "admin")
    return (
      <Page title={m.nav.metrics} lang="en">
        <Denied />
      </Page>
    );
  return (
    <Page title="Engineering metrics" lang="en">
      <Board />
    </Page>
  );
}

function Denied() {
  return (
    <Notice tone="problem" action={{ label: "Go to the call", href: "#/" }}>
      Only administrators can see engineering metrics.
    </Notice>
  );
}

/** The sentence for a failed metrics request. The server's own text is not shown. */
function failureText(error: unknown): string {
  const status = error instanceof ApiError ? error.status : -1;
  if (status === 503)
    return "Metrics are unavailable right now: the database is slow or down. Calls are not affected.";
  if (status === 0) return "The server cannot be reached.";
  if (status === 404) return "Metrics need accounts to be turned on for this server.";
  return "The metrics could not be loaded.";
}

type Loaded = { window: MetricWindow; overview: MetricsOverview };

function Board() {
  const [window, setWindow] = useState<MetricWindow>("1h");
  const [version, setVersion] = useState(0);
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(true);

  const denied = error instanceof ApiError && error.status === 403;
  // Read by the timers, which must not start a request while one is running.
  const busyNow = useRef(true);
  const settledAt = useRef(0);

  // biome-ignore lint/correctness/useExhaustiveDependencies: `version` repeats the request
  useEffect(() => {
    // Refused once, asked no more: a timer that fires late must not ask again.
    if (denied) return;
    let current = true;
    busyNow.current = true;
    setBusy(true);
    api
      .metrics(window)
      .then((overview) => {
        if (!current) return;
        setLoaded({ window, overview });
        setError(null);
      })
      .catch((reason) => current && setError(reason))
      .finally(() => {
        if (!current) return;
        busyNow.current = false;
        settledAt.current = Date.now();
        setBusy(false);
      });
    return () => {
      current = false;
    };
  }, [window, version, denied]);

  /** Ask again, unless a request is already running. */
  const refresh = useCallback(() => {
    if (!busyNow.current) setVersion((n) => n + 1);
  }, []);

  // New figures every minute while the page is in view, and at once on coming back
  // to a page whose figures are older than that. None once access is refused.
  useEffect(() => {
    if (denied) return;
    const timer = setInterval(() => {
      if (!document.hidden) refresh();
    }, REFRESH_MS);
    const onVisible = () => {
      if (!document.hidden && Date.now() - settledAt.current >= REFRESH_MS) refresh();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [denied, refresh]);

  if (denied) return <Denied />;

  // Figures from another window are never shown under this one's name.
  const overview = loaded?.window === window ? loaded.overview : null;
  const choose = (value: MetricWindow) => {
    setError(null); // an error about the old window says nothing about the new one
    setWindow(value);
  };

  return (
    <div className="metrics" aria-busy={busy}>
      <p className="note">
        How the voice service is performing. These are counts and timings only: no
        transcripts, accounts, phone numbers or conversations are stored with them.
      </p>

      <div className="metrics-bar">
        <fieldset className="segments">
          <legend className="field-label">Time window</legend>
          <div className="segments-row">
            {METRIC_WINDOWS.map((value) => (
              <label key={value} className="segment">
                <input
                  type="radio"
                  name="metrics-window"
                  value={value}
                  checked={window === value}
                  onChange={() => choose(value)}
                />
                <span>{WINDOW_NAMES[value]}</span>
              </label>
            ))}
          </div>
        </fieldset>
        <div className="metrics-refresh">
          <p role="status" className="small">
            {busy
              ? "Loading…"
              : overview && `Updated ${clock(overview.generated_at)}`}
          </p>
          <button type="button" className="btn" aria-disabled={busy} onClick={refresh}>
            <Icon name="refresh" />
            Refresh
          </button>
        </div>
      </div>

      {error !== null && (
        <Notice tone="problem" action={{ label: "Try again", run: refresh, disabled: busy }}>
          {failureText(error)}
          {overview && ` The figures below are from ${clock(overview.generated_at)}.`}
        </Notice>
      )}

      {overview ? (
        <Figures overview={overview} version={version} />
      ) : (
        busy && <Placeholder />
      )}
    </div>
  );
}

function Placeholder() {
  return (
    <ul className="stat-grid" aria-hidden="true">
      {Array.from({ length: 7 }, (_, n) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: identical placeholders
        <li key={n} className="stat">
          <div className="skeleton w-1/2" />
          <div className="skeleton h-8 w-1/3" />
          <div className="skeleton w-2/3" />
        </li>
      ))}
    </ul>
  );
}

function Figures({ overview, version }: { overview: MetricsOverview; version: number }) {
  const window = overview.window;
  return (
    <>
      {warnings(overview, overview.persistence).map((warning) => (
        <Notice key={warning.kind} tone={warning.tone}>
          {warning.text}
        </Notice>
      ))}
      <p className="small">
        {WINDOW_NAMES[window]} from {clock(overview.from, true)} to {clock(overview.to, true)}. The
        last minute is still being counted.
      </p>

      <Section id="metrics-overview" title="Overview">
        <Cards overview={overview} />
      </Section>

      <Section id="metrics-performance" title="Performance">
        <TimingTable
          caption="Speech, replies and suggestions"
          rows={timingRows(overview)}
          first="Measurement"
        />
        <TimingTable
          caption="Language model latency, by purpose and outcome"
          rows={llmRows(overview)}
          first="Purpose (outcome)"
        />
        <LatencyTrend window={window} version={version} />
      </Section>

      <Section id="metrics-reliability" title="Reliability">
        <ProviderTable overview={overview} />
        <ProviderTrend window={window} version={version} />
        <Closes overview={overview} />
        <Pipeline overview={overview} />
      </Section>

      <p className="small metrics-precision">{overview.precision}</p>
    </>
  );
}

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section className="metrics-section" aria-labelledby={id}>
      <h2 id={id} className="heading">
        {title}
      </h2>
      {children}
    </section>
  );
}

function Stat({
  label,
  value,
  detail,
  tone,
}: {
  label: string;
  /** Null when the server did not report it. */
  value: string | null;
  detail: ReactNode;
  tone?: "warn";
}) {
  return (
    <li className="stat" data-tone={tone}>
      <h3 className="stat-label">{label}</h3>
      <p className="stat-value" data-missing={value === null}>
        {value ?? "Not available"}
      </p>
      <p className="small">{detail}</p>
    </li>
  );
}

function Cards({ overview }: { overview: MetricsOverview }) {
  const stt = find(overview, "stt_sessions");
  const pages = find(overview, "pages_open");
  const phones = find(overview, "phone_calls_active");
  const llm = find(overview, "llm_latency");
  const providers = find(overview, "provider_requests");
  const tts = (outcomes?: string[]) =>
    total(providers, (g) => g.a === "tts" && (!outcomes || outcomes.includes(g.b)));
  const llmTotal = total(llm);
  const ttsTotal = tts();
  // Skipped requests were never sent (the provider was paused), so, as in the
  // table below, they are not part of the failure share.
  const providerTotal = total(providers, (g) => g.b !== "skipped");
  const failures = total(providers, inList(FAILED_OUTCOMES));
  const unsaved = backlog(overview);
  const behind = unsaved.minutes > SAVING_BEHIND_MINUTES;
  const level = (value: number | undefined) => (value === undefined ? null : number(value));
  const peakText = (series: typeof stt) => {
    const highest = peak(series);
    return highest === null ? "Not sampled in this window" : `Peak ${number(highest)} in this window`;
  };

  return (
    <ul className="stat-grid">
      <Stat label="Speech-to-text sessions now" value={level(stt?.current)} detail={peakText(stt)} />
      <Stat
        label="Language model requests"
        value={number(llmTotal)}
        detail={
          llmTotal === null
            ? "Not reported"
            : `${number(total(llm, inList(LLM_FAILED)))} failed or timed out`
        }
      />
      <Stat
        label="Speech synthesis requests"
        value={number(ttsTotal)}
        detail={
          ttsTotal === null
            ? "Not reported"
            : `${number(tts(["cached"]))} from cache, ${number(tts(FAILED_OUTCOMES))} failed`
        }
      />
      <Stat
        label="Provider failures"
        value={number(failures)}
        tone={failures ? "warn" : undefined}
        detail={
          providerTotal === null
            ? "Not reported"
            : providerTotal === 0
              ? "No provider requests sent in this window"
              : `${share(failures ?? 0, providerTotal)} of ${count(providerTotal, "request")} sent: failed, timed out or gave up`
        }
      />
      <Stat
        label="Open pages now"
        value={level(pages?.current)}
        detail={`${peakText(pages)}. Phone calls now: ${phones?.current === undefined ? "not available" : number(phones.current)}`}
      />
      <Stat
        label={unsaved.scope === "process" ? "Unsaved metric minutes" : "Unsaved metric minutes in this window"}
        value={number(unsaved.minutes)}
        tone={behind ? "warn" : undefined}
        detail={
          <>
            {behind
              ? "Saving is behind; a restart would lose these"
              : "Normally 2 or 3: the last minutes wait before saving"}
            {unsaved.scope === "window" && ". This server does not report the whole backlog"}
          </>
        }
      />
      <LastSave overview={overview} />
    </ul>
  );
}

function LastSave({ overview }: { overview: MetricsOverview }) {
  const label = "Last successful metrics save";
  const saving = overview.persistence;
  if (!saving)
    return <Stat label={label} value={null} detail="Not reported by this server" />;
  if (!saving.database)
    return <Stat label={label} value="Never" detail="This server keeps no metrics history" />;
  const stale = savingStale(overview, saving);
  const tone = stale ? "warn" : undefined;
  if (!saving.last_saved_at)
    return (
      <Stat
        label={label}
        value="None yet"
        tone={tone}
        detail={`Since the server started at ${clock(saving.process_started_at, true)}`}
      />
    );
  const age = minutesBetween(saving.last_saved_at, overview.generated_at);
  return (
    <Stat
      label={label}
      value={age < 1 ? "Under a minute ago" : `${count(age, "minute")} ago`}
      tone={tone}
      detail={
        <>
          At <time dateTime={saving.last_saved_at}>{clock(saving.last_saved_at, true)}</time>
          {stale && ". Saving may be stuck"}
        </>
      }
    />
  );
}

function TableWrap({ label, children }: { label: string; children: ReactNode }) {
  // Wide tables scroll sideways on a phone; the region can take focus to do so.
  return (
    // biome-ignore lint/a11y/noNoninteractiveTabindex: a scrolling region must be reachable by keyboard
    <div className="table-wrap" tabIndex={0} role="region" aria-label={label}>
      {children}
    </div>
  );
}

function TimingTable({ caption, rows, first }: { caption: string; rows: TimingRow[]; first: string }) {
  return (
    <TableWrap label={caption}>
      <table className="data-table">
        <caption>{caption}</caption>
        <thead>
          <tr>
            <th scope="col">{first}</th>
            <th scope="col">Measurements</th>
            <th scope="col">Average</th>
            <th scope="col">p50</th>
            <th scope="col">p95</th>
            <th scope="col">Maximum</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>
              <th scope="row">{row.label}</th>
              <td>{number(row.count ?? 0)}</td>
              {row.count ? (
                <>
                  <td>{ms(row.avg_ms)}</td>
                  <td>{row.p50_ms == null ? <Few /> : ms(row.p50_ms)}</td>
                  <td>{row.p95_ms == null ? <Few /> : ms(row.p95_ms)}</td>
                  <td>{ms(row.max_ms)}</td>
                </>
              ) : (
                <td colSpan={4} className="data-none">
                  None in this window
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </TableWrap>
  );
}

/** Percentiles need at least 20 measurements; the server leaves them out below that. */
function Few() {
  return (
    <span>
      –<span className="sr-only">, too few measurements</span>
    </span>
  );
}

function Trend({
  state,
  children,
}: {
  state: SeriesState;
  children: (series: MetricSeries[]) => ReactNode;
}) {
  if (state.status === "failed")
    return <Notice tone="problem">{failureText(state.error)} This chart is not shown.</Notice>;
  if (state.status === "loading")
    return (
      <div className="chart chart-loading" aria-hidden="true">
        <div className="skeleton w-1/3" />
        <div className="skeleton chart-skeleton" />
      </div>
    );
  return children(state.series);
}

const LATENCIES: { label: string; request: SeriesRequest }[] = [
  { label: "Speech-to-text latency", request: { name: "stt_reported_latency" } },
  { label: "Language model, suggestions", request: { name: "llm_latency", a: "suggest" } },
  { label: "Language model, summaries", request: { name: "llm_latency", a: "summary" } },
  { label: "Language model, translation", request: { name: "llm_latency", a: "translate" } },
  { label: "Speech first audio, uncached", request: { name: "tts_first_audio" } },
  { label: "Reply queue wait", request: { name: "reply_wait" } },
  { label: "Transcript to suggestions", request: { name: "suggestion_latency" } },
];

function LatencyTrend({ window, version }: { window: MetricWindow; version: number }) {
  const [chosen, setChosen] = useState(0);
  const { label, request } = LATENCIES[chosen];
  const state = useSeries([request], window, version);
  return (
    <div className="trend">
      <label className="field trend-pick">
        <span className="field-label">Latency over time</span>
        <select className="input" value={chosen} onChange={(e) => setChosen(Number(e.target.value))}>
          {LATENCIES.map((item, n) => (
            <option key={item.label} value={n}>
              {item.label}
            </option>
          ))}
        </select>
      </label>
      <Trend state={state}>
        {([series]) => (
          <LineChart
            title={`${label}, per ${count(series.step_minutes, "minute")}`}
            lines={[{ label: "Average" }, { label: "p95", dashed: true }]}
            points={series.points.map(
              (p): ChartPoint => ({ start: p.start, values: [p.avg_ms ?? null, p.p95_ms ?? null] }),
            )}
            format={ms}
          />
        )}
      </Trend>
    </div>
  );
}

const PROVIDER_NAMES: Record<string, string> = {
  stt: "Speech-to-text",
  tts: "Speech synthesis",
  exotel: "Exotel",
  "llm.suggest": "Language model, suggestions",
  "llm.summary": "Language model, summaries",
  "llm.translate": "Language model, translation",
};

function ProviderTrend({ window, version }: { window: MetricWindow; version: number }) {
  const [provider, setProvider] = useState(PROVIDERS[0]);
  // Two requests, each adding up several outcomes on the server.
  const state = useSeries(
    [SERVED_OUTCOMES, FAILED_OUTCOMES].map((outcomes) => ({
      name: "provider_requests",
      a: provider,
      b: outcomes.join(","),
    })),
    window,
    version,
  );
  return (
    <div className="trend">
      <label className="field trend-pick">
        <span className="field-label">Provider requests over time</span>
        <select className="input" value={provider} onChange={(e) => setProvider(e.target.value)}>
          {PROVIDERS.map((value) => (
            <option key={value} value={value}>
              {PROVIDER_NAMES[value]}
            </option>
          ))}
        </select>
      </label>
      <Trend state={state}>
        {([served, failed]) => (
          <LineChart
            title={`${PROVIDER_NAMES[provider]}, per ${count(served.step_minutes, "minute")}`}
            lines={[{ label: "Served" }, { label: "Failed, timed out or gave up", dashed: true }]}
            points={served.points.map((p, i) => ({
              start: p.start,
              values: [p.count ?? 0, failed.points[i]?.count ?? 0],
            }))}
            format={(value) => number(Math.round(value))}
          />
        )}
      </Trend>
    </div>
  );
}

function ProviderTable({ overview }: { overview: MetricsOverview }) {
  const rows = providerRows(overview);
  if (!rows) return <Notice>Provider requests are not reported by this server.</Notice>;
  const caption = "Provider requests by outcome";
  return (
    <TableWrap label={caption}>
      <table className="data-table">
        <caption>{caption}</caption>
        <thead>
          <tr>
            <th scope="col">Provider</th>
            <th scope="col">Served</th>
            <th scope="col">From cache</th>
            <th scope="col">Failed</th>
            <th scope="col">Timed out</th>
            <th scope="col">Gave up</th>
            <th scope="col">Skipped</th>
            <th scope="col">Failure share</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.provider}>
              <th scope="row">{PROVIDER_NAMES[row.provider]}</th>
              <td>{number(row.counts.ok)}</td>
              <td>{number(row.counts.cached)}</td>
              <td>{number(row.counts.failed)}</td>
              <td>{number(row.counts.timeout)}</td>
              <td>{number(row.counts.gave_up)}</td>
              <td>{number(row.counts.skipped)}</td>
              <td>{share(row.failed, row.total - row.counts.skipped)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="small">
        Skipped requests were not sent because the provider was paused after repeated
        failures; they are left out of the failure share.
      </p>
    </TableWrap>
  );
}

const CLOSE_NAMES: Record<string, string> = {
  normal: "Closed normally by the page",
  server: "Closed by the server",
  abnormal: "Lost without a proper close",
};

function Closes({ overview }: { overview: MetricsOverview }) {
  const series = find(overview, "ws_closes");
  const all = total(series);
  return (
    <div className="panel">
      <h3 className="heading">Page connection outcomes</h3>
      {all === null ? (
        <p className="note">Not reported by this server.</p>
      ) : all === 0 ? (
        <p className="note">No page connections closed in this window.</p>
      ) : (
        <ul className="bars">
          {WS_OUTCOMES.map((outcome) => {
            const value = total(series, (g) => g.a === outcome) ?? 0;
            return (
              <li key={outcome} data-outcome={outcome}>
                <span className="bars-label">{CLOSE_NAMES[outcome]}</span>
                <span className="bars-value">
                  {number(value)} ({share(value, all)})
                </span>
                <span className="bars-track" aria-hidden="true">
                  <span style={{ width: `${(value / all) * 100}%` }} />
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

function Pipeline({ overview }: { overview: MetricsOverview }) {
  const saving = overview.persistence;
  const unsaved = backlog(overview);
  const missing = "Not reported by this server";
  return (
    <div className="panel">
      <h3 className="heading">Metrics saving</h3>
      <p className="small">
        {saving
          ? `Counts since the server started at ${clock(saving.process_started_at, true)}, whatever the window. They start again at 0 after a restart.`
          : "Counts since the server started, whatever the window."}
      </p>
      <dl className="facts">
        <dt>{unsaved.scope === "process" ? "Unsaved minutes" : "Unsaved minutes in this window"}</dt>
        <dd>{number(unsaved.minutes)}</dd>
        <dt>Minutes dropped</dt>
        <dd>{number(overview.dropped_minutes)}</dd>
        <dt>Failed saves</dt>
        <dd>{saving ? number(saving.save_failures.save) : missing}</dd>
        <dt>Failed deletions of expired minutes</dt>
        <dd>{saving ? number(saving.save_failures.retention) : missing}</dd>
        <dt>Restarts of the gauge sampler</dt>
        <dd>{saving ? number(saving.worker_restarts.sampler) : missing}</dd>
        <dt>Restarts of the saver</dt>
        <dd>{saving ? number(saving.worker_restarts.saver) : missing}</dd>
      </dl>
    </div>
  );
}
