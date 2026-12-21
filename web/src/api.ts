/**
 * HTTP client. The access token lives only in this module's memory, where
 * nothing persists it. The refresh token is an HttpOnly cookie that JavaScript
 * cannot read, so reloading the page signs in again through `refresh`.
 */

export type User = {
  id: string;
  email: string;
  role: "user" | "operator" | "admin";
  save_history: boolean;
  created_at: string;
};

export type ServerConfig = { auth_required: boolean; registration_open: boolean };

export type Conversation = {
  id: string;
  channel: "talk" | "server" | "phone";
  started_at: string;
  ended_at: string;
  turns: number;
  summary: { who: string; agreed: string; next: string } | null;
};

export type ConversationDetail = Conversation & {
  messages: {
    speaker: "caller" | "me";
    text: string;
    lang: string | null;
    /** Kept only when history was on and the line was translated during the call. */
    translation?: string | null;
    translation_lang?: string | null;
  }[];
};

export type PhoneCall = {
  id: string;
  caller_masked: string;
  started_at: string;
  ended_at: string;
  end_reason: string;
};

/** Days are `YYYY-MM-DD` in the user's own time zone; `to` is included. */
export type Filters = { q: string; from: string; to: string };

export type Page<T> = { items: T[]; total: number; limit: number; offset: number };

/** The windows `/api/admin/metrics` accepts. */
export const METRIC_WINDOWS = ["1h", "6h", "24h", "7d", "14d"] as const;
export type MetricWindow = (typeof METRIC_WINDOWS)[number];
export type MetricKind = "counter" | "timing" | "gauge";

/** Fields every metrics answer shares. Times are UTC ISO strings. */
export type MetricsMeta = {
  window: MetricWindow;
  from: string;
  to: string;
  generated_at: string;
  /**
   * Unsaved minutes inside this window only. For the whole backlog, which is what a
   * restart would lose, read `persistence.unsaved_minutes`.
   */
  unsaved_minutes: number;
  /** Minutes dropped since the server started, because saving fell 12 hours behind. */
  dropped_minutes: number;
  precision: string;
};

/** Which fields are present follows the series' kind; null means not enough data. */
export type MetricValues = {
  count?: number;
  avg_ms?: number | null;
  max_ms?: number | null;
  p50_ms?: number | null;
  p95_ms?: number | null;
  peak?: number | null;
  average?: number | null;
};

export type MetricGroup = { a: string; b: string } & MetricValues;

export type MetricSeriesSummary = {
  name: string;
  kind: MetricKind;
  help: string;
  /** Gauges only: the level now. */
  current?: number;
  groups: MetricGroup[];
};

/**
 * How saving has gone since the server process started. Counts are for the
 * process, never for the window, and start again at 0 after a restart.
 */
export type MetricsPersistence = {
  scope: "process";
  process_started_at: string;
  /** False when this server keeps no metrics history at all. */
  database: boolean;
  save_failures: { save: number; retention: number; shutdown: number };
  worker_restarts: { sampler: number; saver: number };
  /**
   * Every minute held only in memory, whatever the window: what a restart would lose.
   * Absent from servers older than this field.
   */
  unsaved_minutes?: number;
  /** Null until the first successful save in this process. */
  last_saved_at: string | null;
};

export type MetricsOverview = MetricsMeta & {
  series: MetricSeriesSummary[];
  /** Absent from servers older than this field. */
  persistence?: MetricsPersistence;
};

export type MetricPoint = { start: string } & MetricValues;

export type MetricSeries = MetricsMeta & {
  name: string;
  kind: MetricKind;
  a: string;
  b: string;
  step_minutes: number;
  points: MetricPoint[];
};

type Session = { access_token: string; expires_in: number; user: User };

/** `status` 0 means the server could not be reached. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string) {
    super(`${status} ${code}`);
    this.status = status;
    this.code = code;
  }
}

const TIMEOUT_MS = 15_000;
// Required on cookie endpoints: another site cannot send it without our consent.
const CSRF = { "X-Requested-With": "echosaathi" };

let accessToken: string | null = null;
let refreshing: Promise<Session> | null = null;
let onSignedOut: () => void = () => {};

/** Called when the session has ended and only signing in again can help. */
export function setSignedOutHandler(handler: () => void) {
  onSignedOut = handler;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { ...CSRF };
  if (accessToken) headers.Authorization = `Bearer ${accessToken}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch {
    throw new ApiError(0, "unreachable");
  }
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new ApiError(response.status, error?.error?.code ?? "unknown");
  }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

function keep(session: Session): Session {
  accessToken = session.access_token;
  return session;
}

/**
 * One refresh at a time. The token works once, so callers in this tab share a
 * request, and tabs take turns where the browser supports locks.
 */
function refresh(): Promise<Session> {
  const exchange = () => request<Session>("POST", "/api/auth/refresh").then(keep);
  refreshing ??= (
    navigator.locks ? navigator.locks.request("echosaathi-refresh", exchange) : exchange()
  ).finally(() => {
    refreshing = null;
  });
  return refreshing;
}

/** A request as the signed-in user, renewing an expired access token once. */
async function authorised<T>(method: string, path: string, body?: unknown): Promise<T> {
  try {
    return await request<T>(method, path, body);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 401) throw error;
  }
  try {
    await refresh();
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      accessToken = null;
      onSignedOut();
    }
    throw error;
  }
  return request<T>(method, path, body);
}

const TALKS_PER_PAGE = 10;

/** Midnight at the start of a day, where the user is. `days` later, if given. */
function startOfDay(date: string, days = 0): string {
  const [year, month, day] = date.split("-").map(Number);
  return new Date(year, month - 1, day + days).toISOString();
}

function conversationQuery(page: number, { q, from, to }: Filters): string {
  const query = new URLSearchParams({
    limit: String(TALKS_PER_PAGE),
    offset: String(page * TALKS_PER_PAGE),
  });
  if (q.trim()) query.set("q", q.trim());
  if (from) query.set("from", startOfDay(from));
  if (to) query.set("to", startOfDay(to, 1));
  return query.toString();
}

export const api = {
  config: () => request<ServerConfig>("GET", "/api/config"),
  resume: () => refresh().then((session) => session.user),
  signIn: (email: string, password: string) =>
    request<Session>("POST", "/api/auth/login", { email, password }).then((s) => keep(s).user),
  register: (email: string, password: string) =>
    request<Session>("POST", "/api/auth/register", { email, password }).then((s) => keep(s).user),
  async signOut() {
    await request<void>("POST", "/api/auth/logout");
    accessToken = null;
  },
  async signOutEverywhere() {
    await authorised<void>("POST", "/api/auth/logout-all");
    accessToken = null;
  },
  async deleteAccount(password: string) {
    await authorised<void>("DELETE", "/api/me", { password });
    accessToken = null;
  },
  saveHistory: (save_history: boolean) => authorised<User>("PATCH", "/api/me", { save_history }),
  ticket: () =>
    authorised<{ ticket: string }>("POST", "/api/ws-ticket").then((body) => body.ticket),
  conversations: (page: number, filters: Filters) =>
    authorised<Page<Conversation>>(
      "GET",
      `/api/conversations?${conversationQuery(page, filters)}`,
    ),
  conversation: (id: string) =>
    authorised<ConversationDetail>("GET", `/api/conversations/${encodeURIComponent(id)}`),
  deleteConversation: (id: string) =>
    authorised<void>("DELETE", `/api/conversations/${encodeURIComponent(id)}`),
  /** Administrators only; the server answers 403 to anyone else. */
  metrics: (window: MetricWindow) =>
    authorised<MetricsOverview>("GET", `/api/admin/metrics?window=${window}`),
  metricSeries: (name: string, window: MetricWindow, a = "", b = "") =>
    authorised<MetricSeries>(
      "GET",
      `/api/admin/metrics/series?${new URLSearchParams({ name, window, a, b })}`,
    ),
  phoneCalls: (offset: number) =>
    authorised<Page<PhoneCall>>("GET", `/api/phone-calls?limit=20&offset=${offset}`),
};
