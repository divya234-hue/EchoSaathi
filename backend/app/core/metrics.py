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
