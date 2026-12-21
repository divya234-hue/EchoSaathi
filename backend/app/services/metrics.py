"""Telemetry minutes saved to the database, and read back for administrators.

Two background tasks, started and stopped with the application, each restarted
with a growing delay if it fails unexpectedly:

- the sampler, a little after each minute starts, records every gauge into the new
  minute, so a gauge has a value in every minute even when nothing changes. It
  never touches the database, so a slow or failing database cannot stop it;
- the saver saves the minutes that ended at least `GRACE_MINUTES` ago, oldest
  first, and at startup and then once a day deletes rows older than the retention.
  Every database operation has a time limit.

Saving never holds the telemetry lock while talking to the database: the store
closes the minutes under its lock, and a closed minute no longer changes. A failed
or timed-out save is rolled back and leaves the minutes unsaved in memory, so the
next tick tries again. A minute that already has a row (an earlier run of the server
saved part of it) is added to, not replaced. Each saved minute leaves a marker in
the same transaction, so a retry after a commit whose outcome was unclear skips it.

Measurements are not durable until saved: a crash loses whatever is unsaved.
Without a database (sign-in turned off) only the sampler runs.

One server process only. The merge reads a row and writes the sum back, so two
processes saving the same minute at the same moment could lose one's update.
"""

import asyncio
import functools
import logging
import math
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from prometheus_client import Counter, Gauge
from sqlalchemy import RowMapping, and_, bindparam, delete, func, insert, select, update
from sqlalchemy.exc import SQLAlchemyError

from app.core import metrics, telemetry
from app.core.errors import AppError
from app.core.telemetry import (
    BOUNDS_MS,
    MIN_FOR_PERCENTILES,
    SERIES,
    Cell,
    Minute,
    TelemetryStore,
    percentile,
)
from app.db.engine import Database
from app.db.models import BUCKET_COLUMNS, BUCKET_COUNT, metric_flushes, metric_minutes

log = logging.getLogger(__name__)

# A minute is saved once this many whole minutes have passed since it ended.
GRACE_MINUTES = 2
# Seconds after the start of a minute at which the tasks wake.
TICK_OFFSET_S = 2.0
# Minutes saved per transaction, when catching up after an outage.
SAVE_CHUNK_MINUTES = 30
# Time limits. A save chunk covers waiting for the lock and one transaction.
SAVE_CHUNK_TIMEOUT_S = 20.0
DELETE_SLICE_TIMEOUT_S = 30.0
READ_TIMEOUT_S = 10.0
# The shutdown save gives up after this long; the database is closed next.
SHUTDOWN_SAVE_TIMEOUT_S = 10.0
RETENTION_EVERY_S = 24 * 3600
# Expired rows are deleted one hour of minutes per transaction.
DELETE_SLICE_MINUTES = 60
# Markers only matter while a retry is possible: at most MAX_PENDING_MINUTES.
MARKER_KEEP_MINUTES = 24 * 60
BUCKET_VERSION = 1
# A failed task is restarted after 1, 2, 4 ... seconds, at most a minute; the delay
# starts again from 1 s once a run has lasted ten minutes.
RESTART_FIRST_DELAY_S = 1.0
RESTART_MAX_DELAY_S = 60.0
HEALTHY_RUN_S = 600.0

# Window -> (minutes, minutes per point of a time series): at most ~170 points.
WINDOWS: dict[str, tuple[int, int]] = {
    "1h": (60, 1),
    "6h": (6 * 60, 5),
    "24h": (24 * 60, 15),
    "7d": (7 * 24 * 60, 60),
    "14d": (14 * 24 * 60, 180),
}
GAUGES = tuple(name for name, series in SERIES.items() if series.kind == "gauge")

PRECISION = (
    "Timings are in milliseconds. p50 and p95 come from histogram buckets 25% wide: "
    "each is an upper estimate, at most 25% above the true value and never above the "
    f"maximum. They are omitted when a group has fewer than {MIN_FOR_PERCENTILES} values. "
    "Gauge averages are the mean of the level at the end of each minute. The window "
    "includes the current, incomplete minute."
)

if len(BOUNDS_MS) + 1 != BUCKET_COUNT:  # pragma: no cover - a mistake caught at import
    raise RuntimeError("telemetry buckets and metric_minutes columns disagree")


class MetricsUnavailable(AppError):
    status, code = 503, "metrics_unavailable"


Key = tuple[int, str, str, str]  # minute, series, dim_a, dim_b


@dataclass
class Totals:
    """Cells, or database rows, added together."""

    count: int = 0
    total: float = 0.0
    peak: float | None = None
    level_sum: float = 0.0  # gauges: the sum of each minute's last level
    minutes: int = 0  # gauges: minutes with a level
    buckets: list[int] = field(default_factory=lambda: [0] * BUCKET_COUNT)

    def add(
        self,
        count: int,
        total: float,
        peak: float,
        last_sum: float,
        minutes: int,
        buckets: Iterable[int] | None,
    ) -> None:
        self.count += count
        self.total += total
        self.peak = peak if self.peak is None else max(self.peak, peak)
        self.level_sum += last_sum
        self.minutes += minutes
        if buckets is not None:
            mine = self.buckets
            for index, n in enumerate(buckets):
                if n:
                    mine[index] += int(n)

    def add_cell(self, cell: Cell) -> None:
        self.add(cell.count, cell.total, cell.peak, cell.last, 1, cell.buckets)

    def add_row(self, row: RowMapping) -> None:
        current = row["bucket_version"] == BUCKET_VERSION
        buckets = [row[name] for name in BUCKET_COLUMNS] if current else None
        self.add(
            int(row["count"] or 0),
            float(row["sum_value"] or 0),
            float(row["max_value"] or 0),
            float(row["last_sum"] or 0),
            int(row["rows"] or 0),
            buckets,
        )

    def describe(self, kind: str) -> dict[str, Any]:
        if kind == "counter":
            return {"count": self.count}
        peak = None if self.peak is None else round(self.peak, 1)
        if kind == "gauge":
            average = round(self.level_sum / self.minutes, 2) if self.minutes else None
            return {"peak": peak, "average": average}
        enough = self.count >= MIN_FOR_PERCENTILES and self.peak is not None
        return {
            "count": self.count,
            "avg_ms": round(self.total / self.count, 1) if self.count else None,
            "max_ms": peak,
            "p50_ms": percentile(self.buckets, 0.5, self.peak or 0) if enough else None,
            "p95_ms": percentile(self.buckets, 0.95, self.peak or 0) if enough else None,
        }


def _row(key: Key, cell: Cell) -> dict[str, Any]:
    minute, series, a, b = key
    buckets = cell.buckets or [0] * BUCKET_COUNT
    return {
        "minute": minute,
        "series": series,
        "dim_a": a,
        "dim_b": b,
        "count": cell.count,
        "sum_value": cell.total,
        "max_value": cell.peak,
        "last_value": cell.last,
        "bucket_version": BUCKET_VERSION,
        **dict(zip(BUCKET_COLUMNS, buckets, strict=True)),
    }


def _merge(old: RowMapping, new: dict[str, Any]) -> dict[str, Any]:
    """An existing row plus this process's part of the same minute."""
    merged = dict(new)
    merged["count"] = old["count"] + new["count"]
    merged["sum_value"] = old["sum_value"] + new["sum_value"]
    merged["max_value"] = max(old["max_value"], new["max_value"])
    # Ours is the later part of the minute, so ours holds its last level.
    if old["bucket_version"] == BUCKET_VERSION:
        for name in BUCKET_COLUMNS:
            merged[name] = old[name] + new[name]
    return merged


_SET: dict[str, Any] = {
    name: bindparam(f"v_{name}")
    for name in ("count", "sum_value", "max_value", "last_value", "bucket_version", *BUCKET_COLUMNS)
}
_UPDATE = (
    update(metric_minutes)
    .where(
        and_(
            metric_minutes.c.minute == bindparam("k_minute"),
            metric_minutes.c.series == bindparam("k_series"),
            metric_minutes.c.dim_a == bindparam("k_dim_a"),
            metric_minutes.c.dim_b == bindparam("k_dim_b"),
        )
    )
    .values(_SET)
)


def _update_params(row: dict[str, Any]) -> dict[str, Any]:
    params = {f"v_{name}": row[name] for name in _SET}
    params.update({f"k_{name}": row[name] for name in ("minute", "series", "dim_a", "dim_b")})
    return params


def _aggregates() -> list[Any]:
    return [
        func.sum(metric_minutes.c.count).label("count"),
        func.sum(metric_minutes.c.sum_value).label("sum_value"),
        func.max(metric_minutes.c.max_value).label("max_value"),
        func.sum(metric_minutes.c.last_value).label("last_sum"),
        func.count().label("rows"),
        metric_minutes.c.bucket_version,
        *(func.sum(metric_minutes.c[name]).label(name) for name in BUCKET_COLUMNS),
    ]


def _iso(minute: int) -> str:
    return datetime.fromtimestamp(minute * 60, UTC).isoformat().replace("+00:00", "Z")


def restart_delay(failures: int) -> float:
    """Seconds before restarting a task that has failed `failures` times in a row."""
    return min(RESTART_MAX_DELAY_S, RESTART_FIRST_DELAY_S * 2 ** min(max(1, failures) - 1, 16))


def _rows_to_save(chunk: dict[int, Minute], minutes: list[int]) -> dict[Key, dict[str, Any]]:
    return {
        (minute, name, a, b): _row((minute, name, a, b), cell)
        for minute in minutes
        for name, by_dims in chunk[minute].items()
        for (a, b), cell in by_dims.items()
    }


def _memory_totals(held: list[tuple[int, Minute]]) -> dict[tuple[str, str, str], Totals]:
    """Unsaved minutes added up by series and dimensions. Runs in a worker thread."""
    totals: dict[tuple[str, str, str], Totals] = {}
    for _minute, cells in held:
        for name, by_dims in cells.items():
            for (a, b), cell in by_dims.items():
                key = (name, a, b)
                group = totals.get(key)
                if group is None:
                    group = totals[key] = Totals()
                group.add_cell(cell)
    return totals


def choices(value: str) -> tuple[str, ...]:
    """`a` or `b` as given to the series endpoint: one value, or several joined by
    commas. Empty means every value."""
    return tuple(value.split(",")) if value else ()


def _memory_points(
    held: list[tuple[int, Minute]],
    name: str,
    a: tuple[str, ...],
    b: tuple[str, ...],
    since: int,
    step: int,
    size: int,
) -> list[Totals]:
    """One series' unsaved minutes, as points. Runs in a worker thread."""
    points = [Totals() for _ in range(size)]
    for minute, cells in held:
        index = (minute - since) // step
        if not 0 <= index < size:
            continue
        for (cell_a, cell_b), cell in cells.get(name, {}).items():
            if (not a or cell_a in a) and (not b or cell_b in b):
                points[index].add_cell(cell)  # gauges have no dimensions: once a minute
    return points


class MetricsHistory:
    def __init__(
        self,
        database: Database | None,
        retention_days: int,
        store: Callable[[], TelemetryStore] = lambda: telemetry.STORE,
    ) -> None:
        self.database = database
        self.retention_days = retention_days
        self._store = store
        # A save chunk and a read take turns, so a read never counts a minute both in
        # the database and in memory. Both wait for it with a time limit.
        self.lock = asyncio.Lock()
        self._process = uuid.uuid4().hex
        self._tasks: list[asyncio.Task[None]] = []

    @property
    def store(self) -> TelemetryStore:
        return self._store()

    # --- lifecycle -------------------------------------------------------------

    @property
    def running(self) -> bool:
        return any(not task.done() for task in self._tasks)

    async def start(self) -> None:
        """Start the tasks. Calling it again while they run does nothing."""
        if self.running:
            return
        self.store.set_persistent(self.database is not None)
        self._tasks = [asyncio.create_task(self._supervise("sampler", self._sample_loop))]
        if self.database is not None:
            self._tasks.append(asyncio.create_task(self._supervise("saver", self._save_loop)))

    async def stop(self) -> None:
        """Stop the tasks, then save everything recorded so far, the current minute too."""
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        store = self.store
        if self.database is not None:
            try:
                async with asyncio.timeout(SHUTDOWN_SAVE_TIMEOUT_S):
                    await self.save_all()
            except Exception as exc:  # noqa: BLE001 - shutdown goes on either way
                metrics.metrics_save_failures.labels("shutdown").inc()
                log.error(
                    "metrics.shutdown_save_failed",
                    extra={"error": type(exc).__name__, "unsaved_minutes": store.unsaved_count()},
                )
        store.set_persistent(False)  # nothing saves from now on, so stop holding minutes

    async def _supervise(self, name: str, work: Callable[[], Awaitable[None]]) -> None:
        """Run `work` for as long as the application runs, restarting it if it fails."""
        failures = 0
        while True:
            started = time.monotonic()
            try:
                await work()
                raise RuntimeError("the task returned")  # the loops never do
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - restarted below
                failures = 1 if time.monotonic() - started >= HEALTHY_RUN_S else failures + 1
                delay = restart_delay(failures)
                metrics.metrics_worker_restarts.labels(name).inc()
                log.error(
                    "metrics.worker_failed",
                    exc_info=True,
                    extra={
                        "worker": name,
                        "error": type(exc).__name__,
                        "failures": failures,
                        "restart_in_s": delay,
                    },
                )
                await asyncio.sleep(delay)

    def _until_next_tick(self) -> float:
        return 60 - self.store.clock() % 60 + TICK_OFFSET_S

    async def _sample_loop(self) -> None:
        while True:
            self.sample_tick()
            await asyncio.sleep(self._until_next_tick())

    def sample_tick(self) -> None:
        """Sample the gauges and, with a database, close the minutes due to be saved.

        Closing needs no database: it only stops writes to old minutes. Done here, it
        keeps the open minutes, which a read must copy under the lock, to two or
        three even while saving is stuck.
        """
        self.sample_gauges()
        if self.database is not None:
            self.store.close(self.store.minute_now() - GRACE_MINUTES)

    async def _save_loop(self) -> None:
        await self._guarded(self.delete_expired, "retention")
        next_retention = time.monotonic() + RETENTION_EVERY_S
        while True:
            await asyncio.sleep(self._until_next_tick())
            cutoff = self.store.minute_now() - GRACE_MINUTES
            await self._guarded(functools.partial(self.save, cutoff), "save")
            if time.monotonic() >= next_retention:
                next_retention = time.monotonic() + RETENTION_EVERY_S
                await self._guarded(self.delete_expired, "retention")

    async def _guarded(self, work: Callable[[], Awaitable[Any]], stage: str) -> None:
        try:
            await work()
        except Exception as exc:  # noqa: BLE001 - logged and counted; data stays in memory
            metrics.metrics_save_failures.labels(stage).inc()
            log.warning(
                f"metrics.{stage}_failed",
                extra={"error": type(exc).__name__, "unsaved_minutes": self.store.unsaved_count()},
            )

    def sample_gauges(self) -> None:
        """Repeat each gauge's latest level into the current minute."""
        store = self.store
        for name in GAUGES:
            store.add(name, "gauge", "", "", store.current(name))

    # --- saving ----------------------------------------------------------------

    async def save(self, cutoff: int) -> int:
        """Save every unsaved minute before `cutoff`. Returns how many were saved.

        One chunk at a time, each within `SAVE_CHUNK_TIMEOUT_S` and holding the lock
        only for that chunk, so reads are never kept waiting for a whole catch-up.
        """
        database = self.database
        if database is None:
            return 0
        saved = 0
        while True:
            async with asyncio.timeout(SAVE_CHUNK_TIMEOUT_S), self.lock:
                chunk = self.store.close_before(cutoff, SAVE_CHUNK_MINUTES)
                if chunk:
                    await self._write(database, chunk)
                    self.store.mark_saved(chunk)
            if not chunk:
                return saved
            saved += len(chunk)
            metrics.metrics_last_save.set(time.time())
            if len(chunk) < SAVE_CHUNK_MINUTES:
                return saved

    async def save_all(self) -> int:
        """Save everything, the current minute included (it closes: later measurements
        go to the next minute)."""
        store = self.store
        return await self.save(max(store.minute_now(), store.closed_through + 1) + 1)

    async def _write(self, database: Database, chunk: dict[int, Minute]) -> None:
        markers = {f"{self._process}:{minute}": minute for minute in chunk}
        async with database.session() as db:
            done = await db.scalars(
                select(metric_flushes.c.id).where(metric_flushes.c.id.in_(markers))
            )
            minutes = sorted(set(markers.values()) - {markers[i] for i in done})
            if not minutes:
                return
            # Building thousands of rows after an outage is kept off the event loop.
            rows = await asyncio.to_thread(_rows_to_save, chunk, minutes)
            existing = await db.execute(
                select(metric_minutes).where(metric_minutes.c.minute.in_(minutes))
            )
            updates = []
            for old in existing.mappings():
                key = (old["minute"], old["series"], old["dim_a"], old["dim_b"])
                if key in rows:
                    updates.append(_update_params(_merge(old, rows.pop(key))))
            if rows:
                await db.execute(insert(metric_minutes), list(rows.values()))
            if updates:
                await db.execute(_UPDATE, updates)
            await db.execute(
                insert(metric_flushes),
                [{"id": i, "minute": m} for i, m in markers.items() if m in minutes],
            )

    # --- retention -------------------------------------------------------------

    async def delete_expired(self) -> int:
        """Delete rows older than the retention, an hour of minutes per transaction."""
        database = self.database
        if database is None:
            return 0
        now = self.store.minute_now()
        cutoff = now - self.retention_days * 24 * 60
        deleted = 0
        while True:
            async with asyncio.timeout(DELETE_SLICE_TIMEOUT_S), database.session() as db:
                oldest = await db.scalar(
                    select(func.min(metric_minutes.c.minute)).where(
                        metric_minutes.c.minute < cutoff
                    )
                )
                if oldest is None:
                    break
                upper = min(oldest + DELETE_SLICE_MINUTES, cutoff)
                result = await db.execute(
                    delete(metric_minutes).where(metric_minutes.c.minute < upper)
                )
                deleted += result.rowcount or 0  # type: ignore[attr-defined]
        async with asyncio.timeout(DELETE_SLICE_TIMEOUT_S), database.session() as db:
            await db.execute(
                delete(metric_flushes).where(metric_flushes.c.minute < now - MARKER_KEEP_MINUTES)
            )
        if deleted:
            log.info("metrics.expired_deleted", extra={"rows": deleted})
        return deleted

    # --- reading ---------------------------------------------------------------

    def _span(self, window: str) -> tuple[int, int, int]:
        minutes, step = WINDOWS[window]
        now = self.store.minute_now()
        return now - minutes + 1, now, step

    async def _snapshot(
        self, query: Any, since: int
    ) -> tuple[list[RowMapping], list[tuple[int, Minute]]]:
        """Database rows and unsaved minutes, taken together under the lock.

        Waiting for the lock and reading are limited to `READ_TIMEOUT_S`; past that,
        or on a database error, the answer is 503.
        """
        database = self.database
        if database is None:
            raise MetricsUnavailable("Metrics history needs the database.")
        try:
            async with asyncio.timeout(READ_TIMEOUT_S), self.lock:
                async with database.session() as db:
                    rows = list((await db.execute(query)).mappings())
                return rows, self.store.unsaved_minutes(since)
        except TimeoutError:
            log.warning("metrics.read_timed_out", extra={"timeout_s": READ_TIMEOUT_S})
        except (SQLAlchemyError, OSError) as exc:
            log.warning("metrics.read_failed", extra={"error": type(exc).__name__})
        raise MetricsUnavailable("Metrics are unavailable right now.")

    async def overview(self, window: str) -> dict[str, Any]:
        """Every series over the window, by dimension pair."""
        since, now, _step = self._span(window)
        query = (
            select(metric_minutes.c.series, metric_minutes.c.dim_a, metric_minutes.c.dim_b)
            .add_columns(*_aggregates())
            .where(metric_minutes.c.minute.between(since, now))
            .group_by(
                metric_minutes.c.series,
                metric_minutes.c.dim_a,
                metric_minutes.c.dim_b,
                metric_minutes.c.bucket_version,
            )
        )
        rows, held = await self._snapshot(query, since)
        # Adding up memory can mean ~100k cells after a long outage: not on the loop.
        totals = await asyncio.to_thread(_memory_totals, held)
        for row in rows:
            if row["series"] in SERIES:
                key = (row["series"], row["dim_a"], row["dim_b"])
                totals.setdefault(key, Totals()).add_row(row)

        series = []
        for name, spec in SERIES.items():
            groups = [
                {"a": a, "b": b, **t.describe(spec.kind)}
                for (n, a, b), t in sorted(totals.items())
                if n == name
            ]
            entry: dict[str, Any] = {"name": name, "kind": spec.kind, "help": spec.help}
            if spec.kind == "gauge":
                entry["current"] = self.store.current(name)
            entry["groups"] = groups
            series.append(entry)
        return {
            "window": window,
            **self._meta(since, now, held),
            "persistence": self.persistence(),
            "series": series,
        }

    async def series(self, name: str, window: str, a: str = "", b: str = "") -> dict[str, Any]:
        """One series over the window as evenly spaced points, all dimensions added up
        unless `a` or `b` picks some. Each may name several values, joined by commas:
        their counts are added up, as for one series."""
        since, now, step = self._span(window)
        kind = SERIES[name].kind
        slot = ((metric_minutes.c.minute - since) // step).label("slot")
        query = (
            select(slot)
            .add_columns(*_aggregates())
            .where(metric_minutes.c.series == name, metric_minutes.c.minute.between(since, now))
            .group_by(slot, metric_minutes.c.bucket_version)
        )
        a_values, b_values = choices(a), choices(b)
        if a_values:
            query = query.where(metric_minutes.c.dim_a.in_(a_values))
        if b_values:
            query = query.where(metric_minutes.c.dim_b.in_(b_values))
        rows, held = await self._snapshot(query, since)
        size = math.ceil((now - since + 1) / step)
        points = await asyncio.to_thread(
            _memory_points, held, name, a_values, b_values, since, step, size
        )
        for row in rows:
            if 0 <= row["slot"] < size:
                points[row["slot"]].add_row(row)
        return {
            "name": name,
            "kind": kind,
            "window": window,
            "a": a,
            "b": b,
            "step_minutes": step,
            **self._meta(since, now, held),
            "points": [
                {"start": _iso(since + i * step), **p.describe(kind)} for i, p in enumerate(points)
            ],
        }

    def persistence(self) -> dict[str, Any]:
        """How saving has gone since this process started, from the Prometheus series.

        These are process-lifetime counts, not counts for a window: Prometheus keeps
        no history, and a restart sets them back to zero. `scope` and
        `process_started_at` say so in the answer itself.
        """
        last_saved = _gauge_value(metrics.metrics_last_save)
        return {
            "scope": "process",
            "process_started_at": _iso_seconds(metrics.PROCESS_STARTED_AT),
            "database": self.database is not None,
            # Every minute waiting to be saved, whatever the window. The overview's
            # own `unsaved_minutes` counts only those inside the window.
            "unsaved_minutes": self.store.unsaved_count(),
            "save_failures": _counts(metrics.metrics_save_failures, "stage", metrics.SAVE_STAGES),
            "worker_restarts": _counts(
                metrics.metrics_worker_restarts, "worker", metrics.METRICS_WORKERS
            ),
            # Never set means never saved in this process; 0 is the gauge's start value.
            "last_saved_at": _iso_seconds(last_saved) if last_saved else None,
        }

    def _meta(self, since: int, now: int, held: list[tuple[int, Minute]]) -> dict[str, Any]:
        return {
            "from": _iso(since),
            "to": _iso(now + 1),
            "generated_at": _iso_now(),
            "unsaved_minutes": len(held),
            "dropped_minutes": self.store.dropped_minutes,
            "precision": PRECISION + self._retention_note(now - since + 1),
        }

    def _retention_note(self, window_minutes: int) -> str:
        """Said when the window reaches back past what is kept, so a total is not
        read as the whole window's."""
        kept = self.retention_days * 24 * 60
        if window_minutes <= kept:
            return ""
        days = f"{self.retention_days} day{'s' if self.retention_days != 1 else ''}"
        return (
            f" Only the last {days} are kept (METRICS_RETENTION_DAYS), so figures for "
            "this window cover that period at most."
        )


def _counts(counter: Counter, label: str, values: Iterable[str]) -> dict[str, int]:
    """A labelled counter's totals, through prometheus_client's public `collect()`.

    Every declared label value is present, at 0 until it first counts.
    """
    found = dict.fromkeys(values, 0)
    for family in counter.collect():
        for sample in family.samples:
            value = sample.labels.get(label)
            if sample.name.endswith("_total") and value in found:
                found[value] = int(sample.value)
    return found


def _gauge_value(gauge: Gauge) -> float:
    return next((s.value for family in gauge.collect() for s in family.samples), 0.0)


def _iso_seconds(timestamp: float) -> str:
    moment = datetime.fromtimestamp(timestamp, UTC).replace(microsecond=0)
    return moment.isoformat().replace("+00:00", "Z")


def _iso_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
