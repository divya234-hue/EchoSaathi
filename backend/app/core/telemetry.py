"""Operational measurements, kept per minute in memory until they are saved.

Every series is declared in `SERIES` with the values each of its two dimensions may
take. Anything else is recorded as `other`, so a dimension can never hold a user,
a conversation, a language, a text or an error message.

Recording never raises and never waits on I/O: a measurement must not be able to
break or slow a call. It is thread-safe, because provider requests finish in worker
threads.

`app.services.metrics` saves completed minutes to the database and answers the
admin metrics API. Prometheus (`app.core.metrics`) is separate and unchanged.
Where a series here has a Prometheus twin, `record` updates both, so the two cannot
disagree.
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

# Minutes kept in memory once saved (or always, without a database): the metrics
# API reads older minutes from the database.
KEEP_MINUTES = 2 * 60
# Unsaved minutes kept while the database is unreachable, at most.
MAX_PENDING_MINUTES = 12 * 60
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
    "set_translation",
    "unknown",
    "invalid",
    "malformed",
)
# A translation that was sent: "ok", or why there is none. "skipped": not sent at all.
TRANSLATION_OUTCOMES = ("ok", "failed", "timeout", "breaker_open", "skipped")
# Why a translation failed ("provider", "invalid") or was skipped (the rest).
# "none": it succeeded, timed out or met an open breaker; the outcome says it all.
TRANSLATION_REASONS = (
    "none",
    "provider",
    "invalid",
    "empty",
    "too_long",
    "same_language",
    "unsupported",
    "unavailable",
    "busy",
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
    # Phase 4: transcript translation. No language, user or text, by design.
    "translations": Series(
        "counter",
        "Transcript translations by outcome",
        TRANSLATION_OUTCOMES,
        TRANSLATION_REASONS,
        _counter(metrics.translations, 1),
    ),
    "translation_latency": Series(
        "timing",
        "Translation request duration, retries included",
        ("ok", "failed", "timeout"),
        prometheus=_histogram(metrics.translation_seconds, 1),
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
    """One minute of one series with one pair of dimension values.

    `total` is the sum of the values: milliseconds for timings, levels for gauges.
    """

    count: int = 0
    total: float = 0.0
    peak: float = 0.0
    last: float = 0.0
    buckets: list[int] | None = None

    def copy(self) -> "Cell":
        buckets = None if self.buckets is None else list(self.buckets)
        return Cell(self.count, self.total, self.peak, self.last, buckets)


@dataclass(frozen=True)
class Stats:
    count: int
    total: float
    peak: float
    p50: float | None = None
    p95: float | None = None
    last: float | None = None


# One minute: series name -> (a, b) -> cell. Keyed by name first, so reading one
# series never walks the others.
Minute = dict[str, dict[tuple[str, str], Cell]]


@dataclass(frozen=True)
class Measurement:
    """A cell with its place, as handed to the writer and the metrics API."""

    minute: int
    name: str
    a: str
    b: str
    cell: Cell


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
    """Minutes in memory, until the metrics writer has saved them.

    A minute is *open* until the writer closes it. After that nothing changes it:
    a measurement stamped with a closed minute (the clock stepped back, or the
    shutdown flush closed the current minute) is added to the minute after the
    last closed one instead. So a closed minute can be read without the lock.

    Without persistence (no database), minutes older than `keep_minutes` are
    dropped. With it, saved minutes are kept for `keep_minutes` and unsaved ones
    for up to `max_pending_minutes`; past that the oldest are dropped, with a
    warning, so a long database outage cannot exhaust memory.
    """

    clock: Callable[[], float] = time.time
    keep_minutes: int = KEEP_MINUTES
    max_pending_minutes: int = MAX_PENDING_MINUTES
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _minutes: dict[int, Minute] = field(default_factory=dict)
    _gauges: dict[str, float] = field(default_factory=dict)
    _closed_through: int = -1
    _saved: set[int] = field(default_factory=set)
    persistent: bool = False
    dropped_minutes: int = 0

    def minute_now(self) -> int:
        return int(self.clock() // 60)

    @property
    def closed_through(self) -> int:
        """The last minute closed by the writer; -1 before the first save."""
        with self._lock:
            return self._closed_through

    # --- recording (under the lock) ----------------------------------------

    def _cell(self, minute: int, name: str, dims: tuple[str, str]) -> Cell:
        cells = self._minutes.get(minute)
        if cells is None:
            cells = self._minutes[minute] = {}
            self._prune(minute)
        by_dims = cells.get(name)
        if by_dims is None:
            by_dims = cells[name] = {}
        cell = by_dims.get(dims)
        if cell is None:
            cell = by_dims[dims] = Cell()
        return cell

    def _prune(self, now: int) -> None:
        """Called with the lock held, once per new minute and after each save."""
        dropped = 0
        for minute in [m for m in self._minutes if m <= now - self.keep_minutes]:
            if not self.persistent or minute in self._saved:
                del self._minutes[minute]
                self._saved.discard(minute)
            elif minute <= now - self.max_pending_minutes:
                del self._minutes[minute]
                dropped += 1
        if dropped:
            self.dropped_minutes += dropped
            metrics.metrics_dropped_minutes.inc(dropped)
            log.warning(
                "telemetry.unsaved_minutes_dropped",
                extra={"minutes": dropped, "dropped_total": self.dropped_minutes},
            )
        metrics.metrics_unsaved_minutes.set(self._unsaved_count())

    def _unsaved_count(self) -> int:
        """With the lock held. Without persistence nothing is waiting to be saved."""
        if not self.persistent:
            return 0
        return sum(1 for minute in self._minutes if minute not in self._saved)

    def add(self, name: str, kind: Kind, a: str, b: str, value: float) -> None:
        minute = self.minute_now()
        with self._lock:
            minute = max(minute, self._closed_through + 1)
            cell = self._cell(minute, name, (a, b))
            if kind == "gauge":
                self._gauges[name] = value
                cell.peak = value if cell.count == 0 else max(cell.peak, value)
                cell.last = value
                cell.total += value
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

    def set_persistent(self, persistent: bool) -> None:
        """Whether a writer saves minutes; the writer sets it when it starts and stops."""
        with self._lock:
            self.persistent = persistent
            metrics.metrics_unsaved_minutes.set(self._unsaved_count())

    def unsaved_count(self) -> int:
        with self._lock:
            return self._unsaved_count()

    def reset(self) -> None:
        with self._lock:
            self._minutes.clear()
            self._gauges.clear()
            self._saved.clear()
            self._closed_through = -1
            self.dropped_minutes = 0

    def current(self, name: str) -> float:
        """A gauge's latest value, 0 if never set."""
        with self._lock:
            return self._gauges.get(name, 0.0)

    # --- the writer ----------------------------------------------------------

    def close(self, cutoff: int) -> None:
        """Stop writes to every minute before `cutoff`; later ones go to the next minute."""
        with self._lock:
            self._closed_through = max(self._closed_through, cutoff - 1)

    def close_before(self, cutoff: int, limit: int) -> dict[int, Minute]:
        """Close every minute before `cutoff`; return up to `limit` unsaved closed ones.

        The minutes are returned by reference: closed, they no longer change.
        """
        with self._lock:
            self._closed_through = max(self._closed_through, cutoff - 1)
            unsaved = sorted(
                m for m in self._minutes if m <= self._closed_through and m not in self._saved
            )
            return {m: self._minutes[m] for m in unsaved[:limit]}

    def mark_saved(self, minutes: Iterable[int]) -> None:
        with self._lock:
            self._saved.update(m for m in minutes if m in self._minutes)
            self._prune(self.minute_now())

    # --- reading -------------------------------------------------------------

    def unsaved_minutes(self, since: int) -> list[tuple[int, Minute]]:
        """The minutes not yet in the database, from minute `since` on, oldest first.

        Cheap enough for the event loop: under the lock it copies only the open
        minutes (normally one or two) and takes references to closed ones, which no
        longer change. Reading the result, however large, needs no lock.
        """
        with self._lock:
            closed_through = self._closed_through
            picked = sorted(
                (minute, cells)
                for minute, cells in self._minutes.items()
                if minute >= since and minute not in self._saved
            )
            return [
                (minute, _copy_minute(cells) if minute > closed_through else cells)
                for minute, cells in picked
            ]

    def unsaved(self, names: Iterable[str], since: int) -> list[Measurement]:
        """Measurements not yet in the database, from minute `since` on."""
        wanted = set(names)
        return [
            Measurement(minute, name, a, b, cell)
            for minute, cells in self.unsaved_minutes(since)
            for name, by_dims in cells.items()
            if name in wanted
            for (a, b), cell in by_dims.items()
        ]

    def measurements(self) -> list[Measurement]:
        """Everything held in memory, copied. For tests and diagnostics."""
        with self._lock:
            return [
                Measurement(minute, name, a, b, cell.copy())
                for minute, cells in self._minutes.items()
                for name, by_dims in cells.items()
                for (a, b), cell in by_dims.items()
            ]

    def summary(self, name: str, window_s: float) -> dict[tuple[str, str], Stats]:
        """Totals over the last `window_s` seconds of memory, the current minute included."""
        kind = SERIES[name].kind
        since = self.minute_now() - max(1, math.ceil(window_s / 60)) + 1
        with self._lock:
            picked = [
                (minute, cells.get(name))
                for minute, cells in self._minutes.items()
                if minute >= since
            ]
            copied = [
                (minute, {dims: cell.copy() for dims, cell in by_dims.items()})
                for minute, by_dims in picked
                if by_dims
            ]
        grouped: dict[tuple[str, str], list[Cell]] = {}
        for _minute, by_dims in sorted(copied, key=lambda item: item[0]):
            for dims, cell in by_dims.items():
                grouped.setdefault(dims, []).append(cell)
        return {dims: _combine(kind, cells) for dims, cells in grouped.items()}


def _copy_minute(cells: Minute) -> Minute:
    return {
        name: {dims: c.copy() for dims, c in by_dims.items()} for name, by_dims in cells.items()
    }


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
