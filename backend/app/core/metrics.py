"""Prometheus metrics. Labels are small fixed sets: never a user, path or message."""

from prometheus_client import Counter, Gauge, Histogram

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
