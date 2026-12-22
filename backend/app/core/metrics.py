"""Prometheus metrics. Labels are small fixed sets: never a user, path or message."""

import time

from prometheus_client import Counter, Gauge, Histogram

# Every counter below starts at zero with the process, so a count read from one
# covers the time since then, not a chosen window.
PROCESS_STARTED_AT = time.time()

_LATENCY = (0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 15, 30)

http_requests = Counter("http_requests_total", "HTTP requests", ["method", "route", "status"])
http_seconds = Histogram("http_request_seconds", "HTTP latency", ["route"], buckets=_LATENCY)

ws_connections = Gauge("ws_connections", "Open WebSockets", ["kind"])
ws_rejected = Counter("ws_rejected_total", "Refused or closed WebSockets", ["reason"])

stt_connects = Counter("stt_connects_total", "Speech-to-text connection attempts", ["outcome"])
stt_seconds = Histogram("stt_latency_seconds", "Latency reported by the provider", buckets=_LATENCY)
tts_first_audio = Histogram("tts_first_audio_seconds", "Uncached reply latency", buckets=_LATENCY)
tts_requests = Counter("tts_requests_total", "Replies synthesised", ["outcome"])
llm_seconds = Histogram("llm_request_seconds", "Chat completion latency", buckets=_LATENCY)
llm_requests = Counter("llm_requests_total", "Chat completions", ["outcome"])
llm_tokens = Counter("llm_tokens_total", "Tokens reported by the provider", ["kind"])
circuit_open = Gauge("circuit_open", "1 while calls to a provider are paused", ["provider"])

phone_calls = Counter("phone_calls_total", "Inbound phone calls", ["outcome"])
phone_calls_active = Gauge("phone_calls_active", "Phone calls in progress")

# Added for the engineering dashboard. Updated through `app.core.telemetry`.
llm_purpose_seconds = Histogram(
    "llm_purpose_seconds", "Chat completion duration", ["purpose", "outcome"], buckets=_LATENCY
)
llm_purpose_tokens = Counter("llm_purpose_tokens_total", "Tokens", ["purpose", "kind"])
reply_wait = Histogram(
    "reply_wait_seconds", "Time a reply waited behind earlier ones", buckets=_LATENCY
)
reply_first_audio = Histogram(
    "reply_first_audio_seconds",
    "Reply received to first audio",
    ["output", "cache"],
    buckets=_LATENCY,
)
suggestion = Histogram(
    "suggestion_seconds", "Transcript sent to suggestions sent", buckets=_LATENCY
)
suggestions = Counter("suggestions_total", "Suggestion requests", ["outcome"])
ws_closes = Counter("ws_closes_total", "Page WebSockets closed", ["outcome"])
ws_messages = Counter("ws_messages_total", "Page messages", ["type"])
call_events = Counter("call_events_total", "Transcripts and replies", ["event"])
stt_reconnects = Counter("stt_reconnects_total", "Speech-to-text reconnections")
stt_sessions = Gauge("stt_sessions_active", "Speech-to-text sessions running")
exotel_hangups = Counter("exotel_hangups_total", "Phone hang-up requests", ["outcome"])
# Transcript translation (Phase 4). `outcome` is one of telemetry.TRANSLATION_OUTCOMES.
translations = Counter("translations_total", "Transcript translations", ["outcome"])
translation_seconds = Histogram(
    "translation_seconds",
    "Transcript translation requests sent to the provider",
    ["outcome"],
    buckets=_LATENCY,
)

# The metrics history (`app.services.metrics`): whether measurements reach the database.
metrics_save_failures = Counter(
    "metrics_save_failures_total",
    "Failed attempts to save metric minutes or delete expired ones",
    ["stage"],  # SAVE_STAGES
)
SAVE_STAGES = ("save", "retention", "shutdown")
metrics_unsaved_minutes = Gauge(
    "metrics_unsaved_minutes", "Metric minutes held only in memory, not yet saved"
)
metrics_dropped_minutes = Counter(
    "metrics_dropped_minutes_total", "Unsaved metric minutes dropped to keep memory bounded"
)
metrics_last_save = Gauge(
    "metrics_last_save_timestamp_seconds", "When metric minutes were last saved (Unix time)"
)
metrics_worker_restarts = Counter(
    "metrics_worker_restarts_total",
    "Metrics background tasks restarted after an unexpected error",
    ["worker"],  # METRICS_WORKERS
)
METRICS_WORKERS = ("sampler", "saver")

# Runtime health (Phase 7A, `app.core.runtime`). Labels are fixed sets: pool is one of
# RUNTIME_POOLS, state one of POOL_STATES, stat one of LAG_STATS, measurement one of
# RUNTIME_MEASUREMENTS. Nothing about a user, call or message.
RUNTIME_POOLS = ("provider", "translation")
POOL_STATES = ("active", "waiting")
LAG_STATS = ("p50", "p95", "p99", "max")
RUNTIME_MEASUREMENTS = ("loop_lag", "rss", "threads", "tasks", "pools", "cleanup")
loop_lag = Histogram(
    "runtime_event_loop_lag_seconds",
    "How late the event loop ran a timer: time the loop was blocked or overloaded",
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
loop_lag_window = Gauge(
    "runtime_event_loop_lag_window_seconds",
    "Event-loop lag over the last minute: p50, p95, p99 and max",
    ["stat"],
)
pool_tasks = Gauge(
    "runtime_pool_tasks",
    "Work in a thread pool: running (active) or queued (waiting)",
    ["pool", "state"],
)
pool_workers = Gauge("runtime_pool_workers", "Most threads a pool may run at once", ["pool"])
pool_utilization = Gauge(
    "runtime_pool_utilization", "Share of a pool's threads busy, 0 to 1", ["pool"]
)
rss_bytes = Gauge("runtime_rss_bytes", "Resident memory of this process, in bytes")
threads = Gauge("runtime_threads", "Python threads alive in this process")
asyncio_tasks = Gauge("runtime_asyncio_tasks", "Tasks scheduled on the event loop")
cleanup_tasks = Gauge(
    "runtime_cleanup_tasks",
    "Call-closing work still running after its page left: summaries and history saves",
)
history_saves_active = Gauge("runtime_history_saves_active", "History saves in progress")
runtime_available = Gauge(
    "runtime_measurement_available",
    "1 if a runtime measurement worked at its last attempt, 0 if it failed or is unsupported",
    ["measurement"],
)
runtime_errors = Counter(
    "runtime_sampler_errors_total", "Runtime measurements that raised an error", ["measurement"]
)

# --- Audio forwarding (Phase 7B-0): where captured frames go -----------------
# One frame is 32 ms of 16 kHz audio. `stage` is one of AUDIO_STAGES:
#   received  whole frames accepted from the page (or this machine's microphone)
#   dropped   the oldest queued frame thrown away because the queue was full
#   sent      frames taken from the queue and sent to the speech provider
#   gap       silence sent because no frame was queued at a tick
#   muted     frames replaced by silence while the app was speaking
# For each session: received = sent + dropped + still queued.
AUDIO_STAGES = ("received", "dropped", "sent", "gap", "muted")
audio_frames = Counter("audio_frames_total", "Audio frames by forwarding stage", ["stage"])
audio_pump_resets = Counter(
    "audio_pump_resets_total",
    "Times the forwarding schedule fell more than its limit behind and resumed instead "
    "of catching up",
)
audio_pump_skipped_ticks = Counter(
    "audio_pump_skipped_ticks_total",
    "Frame slots given up by those resets: audio that stays queued (or is later dropped)",
)
audio_send_seconds = Counter(
    "audio_send_seconds_total",
    "Time spent waiting for the speech provider socket to accept frames",
)
audio_queue_frames = Gauge(
    "audio_queue_frames", "Frames waiting to be forwarded, summed over live sessions"
)
audio_queue_frames_max = Gauge(
    "audio_queue_frames_max", "Frames waiting in the fullest session's queue"
)
