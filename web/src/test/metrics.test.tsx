import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { MetricGroup, MetricsOverview, MetricsPersistence, User } from "../api";
import { AuthProvider } from "../auth";
import { I18nProvider } from "../i18n";
import { en } from "../i18n/en";
import { linePath, niceMax } from "../pages/metrics/Chart";
import { Metrics } from "../pages/metrics/Metrics";
import { ms, share, warnings } from "../pages/metrics/read";
import { Root } from "../Root";
import { ThemeProvider } from "../theme";
import { stubSocket } from "./socket";

const admin: User = {
  id: "u1",
  email: "ops@example.com",
  role: "admin",
  save_history: false,
  created_at: "2026-01-01T00:00:00Z",
};

/** Every series the server declares, as `GET /api/admin/metrics` lists them. */
const KINDS: Record<string, "counter" | "timing" | "gauge"> = {
  stt_reported_latency: "timing",
  stt_segment: "timing",
  llm_latency: "timing",
  llm_tokens: "counter",
  tts_first_audio: "timing",
  reply_wait: "timing",
  reply_first_audio: "timing",
  suggestion_latency: "timing",
  suggestions: "counter",
  provider_requests: "counter",
  ws_closes: "counter",
  stt_reconnects: "counter",
  http_requests: "counter",
  ws_messages: "counter",
  call_events: "counter",
  exotel_hangups: "counter",
  pages_open: "gauge",
  stt_sessions: "gauge",
  phone_calls_active: "gauge",
};

const timing = (count: number, extra: Partial<MetricGroup> = {}): MetricGroup => ({
  a: "",
  b: "",
  count,
  avg_ms: 400,
  max_ms: 900,
  p50_ms: count >= 20 ? 350 : null,
  p95_ms: count >= 20 ? 800 : null,
  ...extra,
});

function overviewOf(
  groups: Record<string, MetricGroup[]> = {},
  extra: Partial<MetricsOverview> = {},
  current: Record<string, number> = {},
): MetricsOverview {
  return {
    window: "1h",
    from: "2026-12-21T09:00:00Z",
    to: "2026-12-21T10:00:00Z",
    generated_at: "2026-12-21T10:00:05Z",
    unsaved_minutes: 2,
    dropped_minutes: 0,
    precision: "Timings are in milliseconds.",
    series: Object.entries(KINDS).map(([name, kind]) => ({
      name,
      kind,
      help: name,
      ...(kind === "gauge" ? { current: current[name] ?? 0 } : {}),
      groups: groups[name] ?? [],
    })),
    ...extra,
  };
}

const busy = overviewOf(
  {
    llm_latency: [
      timing(30, { a: "suggest", b: "ok" }),
      timing(4, { a: "suggest", b: "timeout" }),
      timing(2, { a: "summary", b: "failed" }),
    ],
    provider_requests: [
      { a: "tts", b: "ok", count: 10 },
      { a: "tts", b: "cached", count: 5 },
      { a: "tts", b: "failed", count: 1 },
      { a: "stt", b: "ok", count: 3 },
      { a: "llm.suggest", b: "timeout", count: 4 },
      { a: "llm.suggest", b: "skipped", count: 6 },
    ],
    ws_closes: [
      { a: "normal", b: "", count: 6 },
      { a: "abnormal", b: "", count: 2 },
    ],
    stt_reported_latency: [timing(25)],
    reply_wait: [timing(3)],
    stt_sessions: [{ a: "", b: "", peak: 4, average: 1.5 }],
    pages_open: [{ a: "", b: "", peak: 7, average: 3 }],
  },
  {},
  { stt_sessions: 2, pages_open: 3, phone_calls_active: 1 },
);

type Answer = Response | Promise<Response>;
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const failure = (status: number, code: string) => json({ error: { code } }, status);

let requests: URL[];
let overview: (url: URL) => Answer;
let seriesAnswer: (url: URL) => Answer;

/** Evenly spaced points, as `GET /api/admin/metrics/series` returns them. */
function seriesOf(url: URL, values: (Partial<MetricGroup> | null)[]) {
  return json({
    ...overviewOf(),
    name: url.searchParams.get("name"),
    kind: KINDS[url.searchParams.get("name") ?? ""],
    a: url.searchParams.get("a") ?? "",
    b: url.searchParams.get("b") ?? "",
    step_minutes: 1,
    points: values.map((value, n) => ({
      start: `2026-12-21T09:${String(n).padStart(2, "0")}:00Z`,
      count: 0,
      ...value,
    })),
  });
}

beforeEach(() => {
  requests = [];
  overview = () => json(busy);
  seriesAnswer = (url) => seriesOf(url, [{ count: 0 }, { count: 0 }]);
  location.hash = "#/metrics";
  vi.stubGlobal("fetch", async (path: string) => {
    const url = new URL(path, "http://test");
    requests.push(url);
    if (url.pathname === "/api/admin/metrics") return overview(url);
    if (url.pathname === "/api/admin/metrics/series") return seriesAnswer(url);
    return failure(404, "not_found");
  });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

function open(user: User = admin) {
  render(
    <ThemeProvider>
      <I18nProvider>
        <Metrics user={user} />
      </I18nProvider>
    </ThemeProvider>,
  );
  return userEvent.setup();
}

const adminCalls = () => requests.filter((url) => url.pathname.startsWith("/api/admin"));
const stat = (label: string) =>
  screen.getByRole("heading", { level: 3, name: label }).closest("li") as HTMLElement;
const statValue = (label: string) =>
  within(stat(label)).getByText((_, el) => el?.classList.contains("stat-value") ?? false)
    .textContent;
const loaded = () => screen.findByRole("heading", { level: 2, name: "Overview" });

// --- What an administrator sees -------------------------------------------------

test("shows loading, then each overview figure from the server's own counts", async () => {
  open();
  expect(screen.getByRole("status").textContent).toBe("Loading…");
  await loaded();
  expect(statValue("Speech-to-text sessions now")).toBe("2");
  expect(within(stat("Speech-to-text sessions now")).getByText("Peak 4 in this window")).toBeTruthy();
  // 30 + 4 + 2 completions; 4 timed out and 2 failed.
  expect(statValue("Language model requests")).toBe("36");
  expect(within(stat("Language model requests")).getByText("6 failed or timed out")).toBeTruthy();
  expect(statValue("Speech synthesis requests")).toBe("16");
  expect(within(stat("Speech synthesis requests")).getByText("5 from cache, 1 failed")).toBeTruthy();
  // tts failed 1 + llm.suggest timeout 4, of 23 sent (29 less 6 skipped), as in the table.
  expect(statValue("Provider failures")).toBe("5");
  expect(within(stat("Provider failures")).getByText(/22% of 23 requests sent/)).toBeTruthy();
  expect(statValue("Open pages now")).toBe("3");
  expect(within(stat("Open pages now")).getByText(/Peak 7 .* Phone calls now: 1/)).toBeTruthy();
  // A server without the `persistence` block only reports the minutes in the window.
  expect(statValue("Unsaved metric minutes in this window")).toBe("2");
  expect(screen.getByRole("status").textContent).toMatch(/^Updated /);
});

test("never shows a figure the API does not report as zero", async () => {
  // A server without the gauges: their cards say so instead of printing 0.
  const partial = overviewOf();
  partial.series = partial.series.filter((s) => !["stt_sessions", "llm_latency"].includes(s.name));
  overview = () => json(partial);
  open();
  await loaded();
  expect(statValue("Speech-to-text sessions now")).toBe("Not available");
  expect(statValue("Language model requests")).toBe("–");
  expect(within(stat("Language model requests")).getByText("Not reported")).toBeTruthy();
  // The last save time is only in Prometheus.
  expect(statValue("Last successful metrics save")).toBe("Not available");
  // A server older than the `persistence` block: said plainly, not shown as 0.
  expect(within(stat("Last successful metrics save")).getByText("Not reported by this server")).toBeTruthy();
  expect(screen.getAllByText("Not reported by this server").length).toBeGreaterThanOrEqual(5);
});

test("an empty window says nothing was measured rather than drawing zeros", async () => {
  overview = () => json(overviewOf());
  seriesAnswer = (url) => seriesOf(url, [{ count: 0 }, { count: 0, avg_ms: null }]);
  open();
  await loaded();
  const timings = screen.getByRole("table", { name: "Speech, replies and suggestions" });
  expect(within(timings).getAllByText("None in this window")).toHaveLength(4);
  expect(screen.getByText("No page connections closed in this window.")).toBeTruthy();
  expect(within(stat("Speech-to-text sessions now")).getByText("Not sampled in this window")).toBeTruthy();
  expect(within(stat("Provider failures")).getByText("No provider requests sent in this window")).toBeTruthy();
  expect(await screen.findByText("No measurements in this window.")).toBeTruthy();
});

test("timings show percentiles only where there are enough measurements", async () => {
  open();
  await loaded();
  const table = screen.getByRole("table", { name: /Language model latency/ });
  const row = (name: string) => within(within(table).getByRole("rowheader", { name }).closest("tr") as HTMLElement);
  expect(row("suggest (ok)").getAllByRole("cell").map((c) => c.textContent)).toEqual([
    "30",
    "400 ms",
    "350 ms",
    "800 ms",
    "900 ms",
  ]);
  // Four values: the server leaves p50 and p95 out, and a screen reader hears why.
  expect(row("suggest (timeout)").getAllByText(", too few measurements")).toHaveLength(2);
  expect(row("translate").getByText("None in this window")).toBeTruthy();
});

test("provider outcomes and connection outcomes add up per row", async () => {
  open();
  await loaded();
  const table = screen.getByRole("table", { name: "Provider requests by outcome" });
  const cells = (name: string) =>
    within(within(table).getByRole("rowheader", { name }).closest("tr") as HTMLElement)
      .getAllByRole("cell")
      .map((c) => c.textContent);
  expect(cells("Speech synthesis")).toEqual(["10", "5", "1", "0", "0", "0", "6.3%"]);
  // Skipped requests never reached the provider, so they are not in the share.
  expect(cells("Language model, suggestions")).toEqual(["0", "0", "0", "4", "0", "6", "100%"]);
  expect(cells("Exotel")[6]).toBe("–");
  expect(screen.getByText("6 (75%)")).toBeTruthy();
  expect(screen.getByText("2 (25%)")).toBeTruthy();
});

test("warns when figures are incomplete or saving is behind", async () => {
  overview = () => json(overviewOf({}, { dropped_minutes: 3, unsaved_minutes: 40 }));
  open();
  await loaded();
  const alerts = screen.getAllByRole("alert").map((a) => a.textContent);
  expect(alerts.some((t) => t?.includes("Some measurements were dropped"))).toBe(true);
  expect(alerts.some((t) => t?.includes("Saving is behind"))).toBe(true);
  expect(stat("Unsaved metric minutes in this window").dataset.tone).toBe("warn");
  expect(fact("Minutes dropped")).toBe("3");
  expect(fact("Unsaved minutes in this window")).toBe("40");
});

// --- Windows, refreshing and failures ---------------------------------------------

test("each window asks the server again and never shows the last window's figures", async () => {
  const actor = open();
  await loaded();
  let release: (r: Response) => void = () => {};
  overview = () => new Promise((resolve) => (release = resolve));
  const radios = screen.getAllByRole("radio");
  expect(radios.map((r) => (r.closest("label") as HTMLElement).textContent)).toEqual([
    "1 hour",
    "6 hours",
    "24 hours",
    "7 days",
    "14 days",
  ]);
  await actor.click(screen.getByRole("radio", { name: "7 days" }));
  expect(screen.queryByRole("heading", { level: 2, name: "Overview" })).toBeNull();
  expect(adminCalls().at(-1)?.searchParams.get("window")).toBe("7d");
  await act(async () => release(json({ ...busy, window: "7d" })));
  await loaded();
  expect(screen.getByRole("radio", { name: "7 days" })).toHaveProperty("checked", true);
  // Charts follow the window too.
  await waitFor(() =>
    expect(
      adminCalls().filter((u) => u.pathname.endsWith("/series") && u.searchParams.get("window") === "7d").length,
    ).toBeGreaterThan(0),
  );
});

test("a server that cannot answer gets a clear message and a retry", async () => {
  overview = () => failure(503, "metrics_unavailable");
  const actor = open();
  expect((await screen.findByRole("alert")).textContent).toContain("Metrics are unavailable right now");
  expect(screen.queryByRole("heading", { level: 2, name: "Overview" })).toBeNull();
  overview = () => json(busy);
  await actor.click(screen.getByRole("button", { name: "Try again" }));
  await loaded();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a failed refresh keeps the last figures and says how old they are", async () => {
  const actor = open();
  await loaded();
  overview = () => Promise.reject(new TypeError("offline"));
  await actor.click(screen.getByRole("button", { name: "Refresh" }));
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toMatch(/cannot be reached\. The figures below are from /);
  expect(statValue("Language model requests")).toBe("36");
});

test("refreshes every minute while the page is in view", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  open();
  await loaded();
  const before = requests.filter((u) => u.pathname === "/api/admin/metrics").length;
  await act(async () => vi.advanceTimersByTime(60_000));
  await waitFor(() =>
    expect(requests.filter((u) => u.pathname === "/api/admin/metrics").length).toBe(before + 1),
  );
});

// --- Charts ---------------------------------------------------------------------

test("charts have a text alternative and their numbers in a table", async () => {
  seriesAnswer = (url) =>
    seriesOf(url, [
      { count: 25, avg_ms: 300, p95_ms: 700 },
      { count: 0, avg_ms: null, p95_ms: null },
      { count: 3, avg_ms: 500, p95_ms: null },
    ]);
  open();
  await loaded();
  const picture = await screen.findByRole("img", { name: /Speech-to-text latency, per 1 minute/ });
  expect(picture.getAttribute("aria-label")).toMatch(/Average: highest 500 ms; p95: highest 700 ms/);
  const numbers = screen.getByRole("table", { name: /Speech-to-text latency, per 1 minute/ });
  // The empty minute is left out of the table.
  expect(within(numbers).getAllByRole("row")).toHaveLength(3);
  expect(within(numbers).getAllByRole("cell").map((c) => c.textContent)).toEqual([
    "300 ms",
    "700 ms",
    "500 ms",
    "–",
  ]);
});

test("choosing a latency or a provider asks only for that series", async () => {
  const actor = open();
  await loaded();
  await actor.selectOptions(
    screen.getByRole("combobox", { name: "Latency over time" }),
    "Language model, summaries",
  );
  await waitFor(() => {
    const last = adminCalls().filter((u) => u.searchParams.get("name") === "llm_latency").at(-1);
    expect(last?.searchParams.get("a")).toBe("summary");
  });

  // The server adds up the outcomes in each comma list.
  seriesAnswer = (url) => {
    const counts: Record<string, number> = { "ok,cached": 5, "failed,timeout,gave_up": 3 };
    return seriesOf(url, [{ count: counts[url.searchParams.get("b") ?? ""] }]);
  };
  await actor.selectOptions(
    screen.getByRole("combobox", { name: "Provider requests over time" }),
    "Speech synthesis",
  );
  const table = await screen.findByRole("table", { name: /Speech synthesis, per 1 minute/ });
  // Served = ok + cached; failed = failed + timeout + gave up.
  expect(within(table).getAllByRole("cell").map((c) => c.textContent)).toEqual(["5", "3"]);
  const asked = adminCalls().filter((u) => u.searchParams.get("a") === "tts");
  expect(new Set(asked.map((u) => u.searchParams.get("b")))).toEqual(
    new Set(["ok,cached", "failed,timeout,gave_up"]),
  );
});

test("a chart that fails says so without hiding the rest", async () => {
  seriesAnswer = () => failure(503, "metrics_unavailable");
  open();
  await loaded();
  const alerts = await screen.findAllByRole("alert");
  expect(alerts[0].textContent).toContain("This chart is not shown.");
  expect(statValue("Language model requests")).toBe("36");
});

test("scrolling tables can be reached by keyboard and are named", async () => {
  open();
  await loaded();
  // Sections are regions too; the scrolling ones are the table frames.
  const regions = screen.getAllByRole("region").filter((r) => r.classList.contains("table-wrap"));
  expect(regions.length).toBeGreaterThanOrEqual(3);
  for (const region of regions) {
    expect(region.getAttribute("tabindex")).toBe("0");
    expect(region.getAttribute("aria-label")).toBeTruthy();
  }
  expect(screen.getByRole("main").getAttribute("lang")).toBe("en");
  expect(screen.getByRole("group", { name: "Time window" })).toBeTruthy();
});

// --- Who may see it ---------------------------------------------------------------

test("other roles are told it is for administrators and nothing is requested", async () => {
  for (const role of ["user", "operator"] as const) {
    open({ ...admin, role });
    expect(screen.getByText("Only administrators can see engineering metrics.")).toBeTruthy();
    expect(screen.queryByRole("radio")).toBeNull();
    cleanup();
  }
  await new Promise((r) => setTimeout(r, 20));
  expect(adminCalls()).toHaveLength(0);
});

test("the server's refusal wins over the role the page believes", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  overview = () => failure(403, "forbidden");
  open(); // the page thinks this is an administrator
  expect(await screen.findByText("Only administrators can see engineering metrics.")).toBeTruthy();
  expect(screen.queryByRole("heading", { level: 2, name: "Overview" })).toBeNull();
  // It stops asking: no figures arrive and no more requests are made.
  const asked = adminCalls().length;
  await act(async () => vi.advanceTimersByTime(180_000));
  expect(adminCalls()).toHaveLength(asked);
});

test("only the declared series and dimension values are requested", async () => {
  const actor = open();
  await loaded();
  await actor.selectOptions(screen.getByRole("combobox", { name: "Provider requests over time" }), "Exotel");
  await waitFor(() => expect(adminCalls().some((u) => u.searchParams.get("a") === "exotel")).toBe(true));
  for (const url of adminCalls()) {
    const keys = [...url.searchParams.keys()].sort();
    if (url.pathname.endsWith("/metrics")) expect(keys).toEqual(["window"]);
    else {
      expect(keys).toEqual(["a", "b", "name", "window"]);
      expect(Object.keys(KINDS)).toContain(url.searchParams.get("name"));
    }
  }
});

// --- In the app -----------------------------------------------------------------

function openApp(role: User["role"]) {
  stubSocket();
  const session = { access_token: "a", expires_in: 900, user: { ...admin, role } };
  vi.stubGlobal("fetch", async (path: string, init: { method: string }) => {
    const url = new URL(path, "http://test");
    requests.push(url);
    if (url.pathname === "/api/config")
      return json({ auth_required: true, registration_open: false });
    if (url.pathname === "/api/auth/refresh" && init.method === "POST") return json(session);
    if (url.pathname === "/api/ws-ticket") return json({ ticket: "t" });
    if (url.pathname === "/api/admin/metrics") return overview(url);
    if (url.pathname === "/api/admin/metrics/series") return seriesAnswer(url);
    return failure(404, "not_found");
  });
  render(
    <ThemeProvider>
      <I18nProvider>
        <AuthProvider>
          <Root />
        </AuthProvider>
      </I18nProvider>
    </ThemeProvider>,
  );
}

test("the menu offers metrics to administrators only", async () => {
  location.hash = "#/settings";
  openApp("admin");
  const nav = await screen.findByRole("navigation", { name: en.nav.label });
  expect(within(nav).getByRole("link", { name: en.nav.metrics }).getAttribute("href")).toBe("#/metrics");
  cleanup();

  for (const role of ["user", "operator"] as const) {
    openApp(role);
    const menu = await screen.findByRole("navigation", { name: en.nav.label });
    expect(within(menu).queryByRole("link", { name: en.nav.metrics })).toBeNull();
    cleanup();
  }
});

test("typing the address as a normal user shows no metrics and asks for none", async () => {
  location.hash = "#/metrics";
  openApp("user");
  expect(await screen.findByText("Only administrators can see engineering metrics.")).toBeTruthy();
  expect(adminCalls()).toHaveLength(0);
  await waitFor(() => expect(document.title).toBe(`${en.nav.metrics} – EchoSaathi`));
});

// --- Reading helpers --------------------------------------------------------------

test("numbers are written plainly", () => {
  expect(ms(null)).toBe("–");
  expect(ms(245.4)).toBe("245 ms");
  expect(ms(1834)).toBe("1.83 s");
  expect(ms(12_340)).toBe("12.3 s");
  expect(share(1, 0)).toBe("–");
  expect(share(2, 2000)).toBe("0.1%");
  expect(share(1, 20_000)).toBe("<0.1%");
  expect(share(1, 3)).toBe("33%");
});

test("the chart scale is round and gaps stay gaps", () => {
  expect(niceMax(0)).toBe(1);
  expect(niceMax(730)).toBe(1000);
  expect(niceMax(130)).toBe(200);
  expect(niceMax(4.2)).toBe(5);
  // A gap splits the line; a value alone is a dot.
  expect(linePath([1, 1, null, 2, null], 2)).toBe("M0.0 90.0L150.0 90.0M450.0 0.0l0 0");
});

test("warnings come only from what the server reports", () => {
  const meta = overviewOf();
  expect(warnings(meta)).toEqual([]);
  expect(warnings({ ...meta, unsaved_minutes: 5 })).toEqual([]);
  expect(warnings({ ...meta, unsaved_minutes: 6 }).map((w) => w.tone)).toEqual(["problem"]);
  expect(warnings({ ...meta, dropped_minutes: 1 })[0].kind).toBe("dropped");
  // The whole backlog decides when the server reports it, not the window's part.
  const outage = { ...meta, unsaved_minutes: 2, persistence: saving({ unsaved_minutes: 600 }) };
  expect(warnings(outage).map((w) => w.kind)).toEqual(["behind"]);
  expect(warnings({ ...meta, unsaved_minutes: 60, persistence: saving({ unsaved_minutes: 3 }) })).toEqual([]);
  // No counts in the text: a changing count must not re-announce the warning.
  expect(warnings({ ...meta, dropped_minutes: 1 })[0].text).toBe(warnings({ ...meta, dropped_minutes: 9 })[0].text);
});

test("chart times carry a date once the chart crosses midnight", async () => {
  // 24 hours apart: different days in every time zone.
  seriesAnswer = (url) =>
    json({
      ...JSON.parse(JSON.stringify(overviewOf())),
      name: url.searchParams.get("name"),
      step_minutes: 15,
      points: [
        { start: "2026-12-20T09:00:00Z", count: 1, avg_ms: 100 },
        { start: "2026-12-21T09:00:00Z", count: 1, avg_ms: 200 },
      ],
    });
  open();
  await loaded();
  const picture = await screen.findByRole("img", { name: /Speech-to-text latency/ });
  expect(picture.getAttribute("aria-label")).toMatch(/from Dec 2\d, .* to Dec 2\d, /);
});

// --- How saving is going (the `persistence` block) ----------------------------------

const saving = (extra: Partial<MetricsPersistence> = {}): MetricsPersistence => ({
  scope: "process",
  process_started_at: "2026-12-21T08:00:00Z",
  database: true,
  save_failures: { save: 3, retention: 1, shutdown: 0 },
  worker_restarts: { sampler: 0, saver: 2 },
  last_saved_at: "2026-12-21T09:58:30Z",
  ...extra,
});
const fact = (term: string) =>
  (screen.getByText(term, { selector: "dt" }).nextElementSibling as HTMLElement).textContent;

test("shows failed saves, restarts and the last save, as counts for the process", async () => {
  overview = () => json({ ...busy, persistence: saving() });
  open();
  await loaded();
  // 10:00:05 on the server's clock, 09:58:30 saved: one whole minute.
  expect(statValue("Last successful metrics save")).toBe("1 minute ago");
  expect(stat("Last successful metrics save").dataset.tone).toBeUndefined();
  expect(fact("Failed saves")).toBe("3");
  expect(fact("Failed deletions of expired minutes")).toBe("1");
  expect(fact("Restarts of the gauge sampler")).toBe("0");
  expect(fact("Restarts of the saver")).toBe("2");
  expect(screen.getByText(/Counts since the server started at .*whatever the window/)).toBeTruthy();
  expect(screen.queryByText(/Saving may be stuck/)).toBeNull();
});

test("a save that is getting old is called out, by the server's clock", async () => {
  overview = () => json({ ...busy, persistence: saving({ last_saved_at: "2026-12-21T09:50:00Z" }) });
  open();
  await loaded();
  expect(statValue("Last successful metrics save")).toBe("10 minutes ago");
  expect(stat("Last successful metrics save").dataset.tone).toBe("warn");
  const alerts = screen.getAllByRole("alert").map((a) => a.textContent);
  expect(alerts.some((t) => t?.includes("Metrics have not been saved for longer than usual"))).toBe(true);
});

test("no save yet, and a server without a database, are told apart", async () => {
  overview = () => json({ ...busy, persistence: saving({ last_saved_at: null }) });
  open();
  await loaded();
  expect(statValue("Last successful metrics save")).toBe("None yet");
  // Started two hours before the answer and never saved: that is stuck.
  expect(stat("Last successful metrics save").dataset.tone).toBe("warn");
  expect(screen.getAllByRole("alert").some((a) => a.textContent?.includes("No metrics have been saved since the server started"))).toBe(true);
  cleanup();

  overview = () =>
    json({ ...busy, persistence: saving({ last_saved_at: null, database: false, process_started_at: "2026-12-21T10:00:00Z" }) });
  open();
  await loaded();
  expect(statValue("Last successful metrics save")).toBe("Never");
  expect(screen.getByText("This server keeps no metrics history")).toBeTruthy();
  expect(screen.queryByText(/Saving may be stuck/)).toBeNull();
});

// --- The whole backlog, not the window's part (audit M1) ------------------------------

test("the unsaved backlog is the whole process's, the same in every window", async () => {
  // Ten hours without saving: 600 minutes in memory, of which 60 fall in the last hour.
  overview = (url) => {
    const window = url.searchParams.get("window") as MetricsOverview["window"];
    const inWindow = window === "1h" ? 60 : 600;
    return json({ ...busy, window, unsaved_minutes: inWindow, persistence: saving({ unsaved_minutes: 600 }) });
  };
  const actor = open();
  await loaded();
  expect(statValue("Unsaved metric minutes")).toBe("600");
  expect(stat("Unsaved metric minutes").dataset.tone).toBe("warn");
  expect(fact("Unsaved minutes")).toBe("600");
  expect(screen.getAllByRole("alert").some((a) => a.textContent?.includes("Saving is behind"))).toBe(true);

  await actor.click(screen.getByRole("radio", { name: "24 hours" }));
  await waitFor(() => expect(screen.getByRole("radio", { name: "24 hours" })).toHaveProperty("checked", true));
  await loaded();
  expect(statValue("Unsaved metric minutes")).toBe("600");
  expect(fact("Unsaved minutes")).toBe("600");
});

test("a short window does not hide a long backlog, and a small one raises nothing", async () => {
  overview = () => json({ ...busy, unsaved_minutes: 60, persistence: saving({ unsaved_minutes: 3 }) });
  open();
  await loaded();
  expect(statValue("Unsaved metric minutes")).toBe("3");
  expect(stat("Unsaved metric minutes").dataset.tone).toBeUndefined();
  expect(screen.queryByText(/Saving is behind/)).toBeNull();
});

// --- Requests per refresh (audit: provider chart) -------------------------------------

const settled = async () => {
  await loaded();
  await waitFor(() => expect(adminCalls().length).toBeGreaterThanOrEqual(4));
  await new Promise((r) => setTimeout(r, 30)); // anything else would have been asked by now
};
const byKind = (urls: URL[]) => ({
  overview: urls.filter((u) => u.pathname === "/api/admin/metrics").length,
  latency: urls.filter((u) => u.pathname.endsWith("/series") && u.searchParams.get("name") !== "provider_requests").length,
  provider: urls.filter((u) => u.searchParams.get("name") === "provider_requests").length,
});

test("each load and each refresh makes four requests: overview, one latency, two provider", async () => {
  const actor = open();
  await settled();
  expect(byKind(adminCalls())).toEqual({ overview: 1, latency: 1, provider: 2 });

  const before = adminCalls().length;
  await actor.click(screen.getByRole("button", { name: "Refresh" }));
  await waitFor(() => expect(adminCalls().length).toBe(before + 4));
  await new Promise((r) => setTimeout(r, 30));
  expect(byKind(adminCalls().slice(before))).toEqual({ overview: 1, latency: 1, provider: 2 });
});

// --- Refreshing without piling up requests (audit: accessibility and UX) --------------

test("refresh does nothing while a request is running", async () => {
  const actor = open();
  await loaded();
  let release: (r: Response) => void = () => {};
  overview = () => new Promise((resolve) => (release = resolve));
  const button = screen.getByRole("button", { name: "Refresh" });
  await actor.click(button);
  expect(button.getAttribute("aria-disabled")).toBe("true");
  const pending = requests.filter((u) => u.pathname === "/api/admin/metrics").length;
  await actor.click(button);
  await actor.click(button);
  expect(requests.filter((u) => u.pathname === "/api/admin/metrics").length).toBe(pending);
  await act(async () => release(json(busy)));
  await waitFor(() => expect(button.getAttribute("aria-disabled")).toBe("false"));
});

test("try again is inert while the retry is running", async () => {
  overview = () => failure(503, "metrics_unavailable");
  const actor = open();
  await screen.findByRole("alert");
  let release: (r: Response) => void = () => {};
  overview = () => new Promise((resolve) => (release = resolve));
  const retry = screen.getByRole("button", { name: "Try again" });
  await actor.click(retry);
  const asked = requests.filter((u) => u.pathname === "/api/admin/metrics").length;
  expect(screen.getByRole("button", { name: "Try again" }).getAttribute("aria-disabled")).toBe("true");
  await actor.click(screen.getByRole("button", { name: "Try again" }));
  expect(requests.filter((u) => u.pathname === "/api/admin/metrics").length).toBe(asked);
  await act(async () => release(json(busy)));
  await loaded();
});

test("the minute timer skips a tick while a request is still running", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  open();
  await loaded();
  overview = () => new Promise(() => {}); // never answers
  await act(async () => vi.advanceTimersByTime(60_000));
  const asked = requests.filter((u) => u.pathname === "/api/admin/metrics").length;
  await act(async () => vi.advanceTimersByTime(120_000));
  expect(requests.filter((u) => u.pathname === "/api/admin/metrics").length).toBe(asked);
});

test("changing the window clears an error about the old one", async () => {
  overview = () => failure(503, "metrics_unavailable");
  const actor = open();
  await screen.findByRole("alert");
  overview = () => new Promise(() => {});
  await actor.click(screen.getByRole("radio", { name: "6 hours" }));
  expect(screen.queryByText(/Metrics are unavailable right now/)).toBeNull();
});

test("a warning whose count changes is not announced again", async () => {
  let unsaved = 40;
  overview = () => json({ ...busy, persistence: saving({ unsaved_minutes: unsaved }) });
  const actor = open();
  await loaded();
  const warning = () => screen.getAllByRole("alert").find((a) => a.textContent?.includes("Saving is behind"));
  const first = warning();
  const text = first?.textContent;
  expect(first).toBeTruthy();
  unsaved = 41;
  await actor.click(screen.getByRole("button", { name: "Refresh" }));
  await waitFor(() => expect(fact("Unsaved minutes")).toBe("41"));
  // The same element, with the same words: nothing new for a screen reader to read.
  expect(warning()).toBe(first);
  expect(warning()?.textContent).toBe(text);
});

function setHidden(hidden: boolean) {
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  document.dispatchEvent(new Event("visibilitychange"));
}

test("coming back to the tab refreshes at once if the figures are over a minute old", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    open();
    await loaded();
    const count = () => requests.filter((u) => u.pathname === "/api/admin/metrics").length;
    const before = count();
    // Back within the minute: nothing to do.
    setHidden(true);
    await act(async () => vi.advanceTimersByTime(20_000));
    setHidden(false);
    expect(count()).toBe(before);
    // Hidden past the minute: the timer skipped its tick, so coming back asks.
    setHidden(true);
    await act(async () => vi.advanceTimersByTime(65_000));
    expect(count()).toBe(before);
    await act(async () => setHidden(false));
    await waitFor(() => expect(count()).toBe(before + 1));
  } finally {
    Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
  }
});
