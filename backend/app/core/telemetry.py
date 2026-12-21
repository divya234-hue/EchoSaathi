"""Operational measurements, kept per minute in memory for the engineering dashboard.

Every series is declared in `SERIES` with the values each of its two dimensions may
take. Anything else is recorded as `other`, so a dimension can never hold a user,
a conversation, a language, a text or an error message.

Recording never raises and never waits on I/O: a measurement must not be able to
break or slow a call. It is thread-safe, because provider requests finish in worker
threads.

Prometheus (`app.core.metrics`) is separate and unchanged. Where a series here has
a Prometheus twin, `record` updates both, so the two cannot disagree.
"""

import logging
import math
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from app.core import metrics

log = logging.getLogger(__name__)

Kind = Literal["timing", "counter", "gauge"]

KEEP_MINUTES = 24 * 60
MIN_FOR_PERCENTILES = 20
OTHER = "other"

# Upper bounds in milliseconds, growing by 25%: a percentile read from these is an
# upper estimate within 25% of the true value (10 ms absolute below 10 ms).
BUCKET_GROWTH = 1.25
BOUNDS_MS: tuple[float, ...] = tuple(
    10 * BUCKET_GROWTH**i for i in range(int(math.log(6000, BUCKET_GROWTH)) + 2)
)

PURPOSES = ("suggest", "summary", "translate")
OUTCOMES = ("ok", "failed", "timeout")
PROVIDERS = ("stt", "tts", "exotel", *(f"llm.{p}" for p in PURPOSES))
PROVIDER_OUTCOMES = ("ok", "failed", "timeout", "skipped", "cached", "gave_up")
MESSAGE_TYPES = (
    "reply",
    "end_call",
    "new_call",
    "start_capture",
    "set_voice",
    "set_phone_line",
    "set_cloned_voice",
    "unknown",
    "invalid",
    "malformed",
)
AREAS = ("api", "ws", "exotel", "health", "metrics", "static")
STATUS_CLASSES = ("1xx", "2xx", "3xx", "4xx", "5xx")


@dataclass(frozen=True)
class Series:
    kind: Kind
    help: str
    a: tuple[str, ...] = ()
    b: tuple[str, ...] = ()
    # Called with (a, b, value) to update the Prometheus twin, if there is one.
    prometheus: Callable[[str, str, float], None] | None = None


def _histogram(histogram: Any, labels: int = 0) -> Callable[[str, str, float], None]:
    def update(a: str, b: str, ms: float) -> None:
        target = histogram.labels(*(a, b)[:labels]) if labels else histogram
        target.observe(ms / 1000)

    return update


def _counter(counter: Any, labels: int = 0) -> Callable[[str, str, float], None]:
    def update(a: str, b: str, n: float) -> None:
        (counter.labels(*(a, b)[:labels]) if labels else counter).inc(n)

    return update


def _gauge(gauge: Any) -> Callable[[str, str, float], None]:
    return lambda _a, _b, value: gauge.set(value)


SERIES: dict[str, Series] = {
    # M1, M2: what Prisma reports. Its meaning of "latency" is not documented.
    "stt_reported_latency": Series("timing", "Speech-to-text latency reported by Prisma"),
    "stt_segment": Series("timing", "Length of a recognised speech segment"),
    # M4: one chat completion, retries included.
    "llm_latency": Series(
        "timing",
        "Chat completion duration",
        PURPOSES,
        OUTCOMES,
        _histogram(metrics.llm_purpose_seconds, 2),
    ),
    "llm_tokens": Series(
        "counter",
        "Tokens reported by the model provider",
        PURPOSES,
        ("input", "output"),
        _counter(metrics.llm_purpose_tokens, 2),
    ),
    # M5: first audio of an uncached reply. Prometheus already has it.
    "tts_first_audio": Series("timing", "Time to first audio, uncached replies"),
    # M6, M7: from the moment the reply reached the server.
    "reply_wait": Series(
        "timing",
        "Time a reply waited behind earlier ones",
        prometheus=_histogram(metrics.reply_wait),
    ),
    "reply_first_audio": Series(
        "timing",
        "Reply received to first audio",
        ("page", "phone", "speaker"),
        ("cached", "uncached"),
        _histogram(metrics.reply_first_audio, 2),
    ),
    # M8
    "suggestion_latency": Series(
        "timing", "Transcript sent to suggestions sent", prometheus=_histogram(metrics.suggestion)
    ),
    "suggestions": Series(
        "counter",
        "Suggestion requests by outcome",
        ("ok", "empty", "failed", "timeout", "cancelled"),
        prometheus=_counter(metrics.suggestions, 1),
    ),
    # M10
    "provider_requests": Series(
        "counter", "Provider requests by outcome", PROVIDERS, PROVIDER_OUTCOMES
    ),
    # M11, M12
    "ws_closes": Series(
        "counter",
        "Page WebSockets closed",
        ("normal", "server", "abnormal"),
        prometheus=_counter(metrics.ws_closes, 1),
    ),
    "stt_reconnects": Series(
        "counter", "Speech-to-text reconnections", prometheus=_counter(metrics.stt_reconnects)
    ),
    # M13
    "http_requests": Series("counter", "HTTP requests", AREAS, STATUS_CLASSES),
    "ws_messages": Series(
        "counter",
        "Page messages by type",
        MESSAGE_TYPES,
        prometheus=_counter(metrics.ws_messages, 1),
    ),
    "call_events": Series(
        "counter",
        "Transcripts and replies",
        ("transcript", "unusable", "reply", "reply_duplicate", "reply_refused"),
        prometheus=_counter(metrics.call_events, 1),
    ),
    "exotel_hangups": Series(
        "counter",
        "Phone hang-up requests",
        ("ok", "failed", "skipped"),
        prometheus=_counter(metrics.exotel_hangups, 1),
    ),
    # M14
    "pages_open": Series("gauge", "Open page WebSockets"),
    "stt_sessions": Series(
        "gauge", "Speech-to-text sessions running", prometheus=_gauge(metrics.stt_sessions)
    ),
    "phone_calls_active": Series("gauge", "Phone calls in progress"),
}


@dataclass
class Cell:
    """One minute of one series with one pair of dimension values."""

    count: int = 0
    total: float = 0.0
    peak: float = 0.0
    last: float = 0.0
    buckets: list[int] | None = None


@dataclass(frozen=True)
class Stats:
    count: int
    total: float
    peak: float
    p50: float | None = None
    p95: float | None = None
    last: float | None = None


def _bucket(ms: float) -> int:
    for index, bound in enumerate(BOUNDS_MS):
        if ms <= bound:
            return index
    return len(BOUNDS_MS)  # above the last bound


def percentile(buckets: list[int], q: float, peak: float) -> float | None:
    """The upper bound of the bucket holding the q-th value, never above the peak."""
    count = sum(buckets)
    if count == 0:
        return None
    rank = max(1, math.ceil(q * count))
    seen = 0
    for index, n in enumerate(buckets):
        seen += n
        if seen >= rank:
            bound = BOUNDS_MS[index] if index < len(BOUNDS_MS) else peak
            return round(min(bound, peak), 1)
    return round(peak, 1)


@dataclass
class TelemetryStore:
    clock: Callable[[], float] = time.time
    keep_minutes: int = KEEP_MINUTES
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _minutes: dict[int, dict[tuple[str, str, str], Cell]] = field(default_factory=dict)
    _gauges: dict[str, float] = field(default_factory=dict)

    def _cell(self, minute: int, key: tuple[str, str, str]) -> Cell:
        cells = self._minutes.get(minute)
        if cells is None:
            cells = self._minutes[minute] = {}
            oldest = minute - self.keep_minutes
            for old in [m for m in self._minutes if m <= oldest]:
                del self._minutes[old]
        cell = cells.get(key)
        if cell is None:
            cell = cells[key] = Cell()
        return cell

    def add(self, name: str, kind: Kind, a: str, b: str, value: float) -> None:
        minute = int(self.clock() // 60)
        with self._lock:
            cell = self._cell(minute, (name, a, b))
            if kind == "gauge":
                self._gauges[name] = value
                cell.peak = value if cell.count == 0 else max(cell.peak, value)
                cell.last = value
                cell.count += 1
            elif kind == "counter":
                cell.count += int(value)
            else:
                cell.count += 1
                cell.total += value
                cell.peak = max(cell.peak, value)
                if cell.buckets is None:
                    cell.buckets = [0] * (len(BOUNDS_MS) + 1)
                cell.buckets[_bucket(value)] += 1

    def reset(self) -> None:
        with self._lock:
            self._minutes.clear()
            self._gauges.clear()

    def current(self, name: str) -> float:
        """A gauge's latest value, 0 if never set."""
        with self._lock:
            return self._gauges.get(name, 0.0)

    def _cells(self, name: str, window_s: float) -> Iterable[tuple[int, str, str, Cell]]:
        now = int(self.clock() // 60)
        since = now - max(1, math.ceil(window_s / 60)) + 1
        for minute, cells in self._minutes.items():
            if minute < since:
                continue
            for (series, a, b), cell in cells.items():
                if series == name:
                    yield minute, a, b, cell

    def summary(self, name: str, window_s: float) -> dict[tuple[str, str], Stats]:
        """Totals over the last `window_s` seconds, the current minute included."""
        kind = SERIES[name].kind
        with self._lock:
            grouped: dict[tuple[str, str], list[Cell]] = {}
            for _minute, a, b, cell in self._cells(name, window_s):
                grouped.setdefault((a, b), []).append(cell)
            return {dims: _combine(kind, cells) for dims, cells in grouped.items()}


def _combine(kind: Kind, cells: list[Cell]) -> Stats:
    count = sum(c.count for c in cells)
    if kind == "counter":
        return Stats(count, float(count), 0.0)
    peak = max(c.peak for c in cells)
    if kind == "gauge":
        return Stats(count, 0.0, peak, last=cells[-1].last)
    total = sum(c.total for c in cells)
    buckets = [sum(column) for column in zip(*(c.buckets or [] for c in cells), strict=False)]
    if count < MIN_FOR_PERCENTILES:
        return Stats(count, total, peak)
    return Stats(
        count, total, peak, percentile(buckets, 0.5, peak), percentile(buckets, 0.95, peak)
    )


STORE = TelemetryStore()
_warned: set[str] = set()


def _allowed(value: str, choices: tuple[str, ...]) -> str:
    if not choices:
        return ""
    return value if value in choices else OTHER


def record(name: str, value: float = 1, a: str = "", b: str = "") -> None:
    """Add a measurement: milliseconds for timings, a count for counters, a level for gauges.

    Never raises: a fault in measuring is logged once per series and otherwise ignored.
    """
    try:
        series = SERIES[name]
        if not math.isfinite(value):
            return
        value = max(0.0, float(value))
        a, b = _allowed(a, series.a), _allowed(b, series.b)
        STORE.add(name, series.kind, a, b, value)
        if series.prometheus is not None:
            series.prometheus(a, b, value)
    except Exception:
        if name not in _warned:
            _warned.add(name)
            log.warning("telemetry.record_failed", extra={"series": str(name)[:40]})


def elapsed_ms(started: float) -> float:
    """Milliseconds since a `time.monotonic()` reading."""
    return (time.monotonic() - started) * 1000


def status_class(status: int) -> str:
    return f"{status // 100}xx" if 100 <= status < 600 else OTHER


def area(route: str) -> str:
    """Which part of the server a route template belongs to."""
    if route.startswith("/api/"):
        return "api"
    if route == "/ws":
        return "ws"
    if route.startswith("/exotel/"):
        return "exotel"
    if route in {"/healthz", "/readyz"}:
        return "health"
    if route == "/metrics":
        return "metrics"
    if route == "unmatched":
        return OTHER
    return "static"
