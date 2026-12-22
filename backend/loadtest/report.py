"""Statistics, server-metric parsing and the JSON report: its shape and its summary."""

from __future__ import annotations

import statistics
from collections import Counter
from typing import Any

from prometheus_client.parser import text_string_to_metric_families

# 2: each run adds `markers` (numbered markers matched to their transcripts),
# `timeseries` (fixed-width buckets over the run) and `profile` (or null).
SCHEMA_VERSION = 2
LOST_GRACE_S = 10.0  # a marker sent this close to the end may just be unanswered yet
LAG_THRESHOLDS = (("over_50ms", "0.05"), ("over_100ms", "0.1"), ("over_250ms", "0.25"))
LATENCIES = (
    "admission",
    "transcript",
    "first_audio",
    "suggestion",
    "translation",
    "recovery",
    "storm_reconnect",
)
RUN_KEYS: dict[str, Any] = {
    "repeat": int,
    "sessions": int,
    "duration_s": (int, float),
    "started_at": str,
    "latency_ms": dict,
    "audio_pace_pct": (int, float, type(None)),
    "generator_pace_pct": (int, float, type(None)),
    "generator_cpu_pct": (int, float, type(None)),
    "errors": dict,
    "provider": dict,
    "server": dict,
    "leftovers": dict,
    "history": dict,
    "events": dict,
    "markers": dict,
    "timeseries": dict,
}
SERVER_KEYS = ("rss_bytes", "threads", "asyncio_tasks", "loop_lag_ms", "pools", "cleanup_tasks")
LEFTOVER_KEYS = (
    "pages",
    "provider_connections",
    "pool_active",
    "pool_waiting",
    "cleanup_tasks",
    "stt_sessions",
    "asyncio_tasks_added",
)


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(q * len(ordered) + 0.999999) - 1))
    return ordered[index]


def latency(values: list[float]) -> dict[str, Any]:
    """Milliseconds: count, p50, p95, p99, max. Values come in seconds."""
    if not values:
        return {"count": 0, "p50": None, "p95": None, "p99": None, "max": None}
    ms = [v * 1000 for v in values]
    return {
        "count": len(ms),
        "p50": round(percentile(ms, 0.50), 1),
        "p95": round(percentile(ms, 0.95), 1),
        "p99": round(percentile(ms, 0.99), 1),
        "max": round(max(ms), 1),
    }


def parse_metrics(text: str) -> dict[tuple[str, tuple[tuple[str, str], ...]], float]:
    """Prometheus text as {(sample name, sorted labels): value}."""
    out = {}
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            out[(sample.name, tuple(sorted(sample.labels.items())))] = float(sample.value)
    return out


def value(metrics: dict, name: str, **labels: str) -> float | None:
    return metrics.get((name, tuple(sorted(labels.items()))))


def server_snapshot(metrics: dict) -> dict[str, Any]:
    """The runtime figures the server exports about itself."""
    lag = {
        stat: (None if v is None else round(v * 1000, 2))
        for stat in ("p50", "p95", "p99", "max")
        for v in [value(metrics, "runtime_event_loop_lag_window_seconds", stat=stat)]
    }
    pools = {
        pool: {
            state: value(metrics, "runtime_pool_tasks", pool=pool, state=state)
            for state in ("active", "waiting")
        }
        for pool in ("provider", "translation")
        if value(metrics, "runtime_pool_workers", pool=pool) is not None
    }
    return {
        "rss_bytes": value(metrics, "runtime_rss_bytes"),
        "threads": value(metrics, "runtime_threads"),
        "asyncio_tasks": value(metrics, "runtime_asyncio_tasks"),
        "loop_lag_ms": lag,
        "pools": pools,
        "cleanup_tasks": value(metrics, "runtime_cleanup_tasks"),
        "pages": value(metrics, "ws_connections", kind="page"),
        "stt_sessions": value(metrics, "stt_sessions_active"),
        "audio": {
            stage: value(metrics, "audio_frames_total", stage=stage)
            for stage in ("received", "dropped", "sent", "gap", "muted")
        },
        "audio_pump_resets": value(metrics, "audio_pump_resets_total"),
        "audio_skipped_ticks": value(metrics, "audio_pump_skipped_ticks_total"),
        "audio_send_s": value(metrics, "audio_send_seconds_total"),
        "audio_queue": value(metrics, "audio_queue_frames"),
        "audio_queue_max": value(metrics, "audio_queue_frames_max"),
        "lag_ticks": lag_ticks(metrics),
    }


def lag_ticks(metrics: dict) -> dict[str, float | None]:
    """Cumulative counts of lag timer ticks, and of ticks later than each threshold."""
    total = value(metrics, "runtime_event_loop_lag_seconds_count")
    out: dict[str, float | None] = {"total": total}
    for name, le in LAG_THRESHOLDS:
        within = value(metrics, "runtime_event_loop_lag_seconds_bucket", le=le)
        out[name] = None if total is None or within is None else total - within
    return out


def peaks(series: list[dict[str, Any]]) -> dict[str, Any]:
    """Start, peak and end of the sampled server figures over a run."""

    def column(get: Any) -> list[float]:
        return [v for s in series if (v := get(s)) is not None]

    def summary(values: list[float]) -> dict[str, Any]:
        if not values:
            return {"start": None, "peak": None, "end": None}
        return {"start": values[0], "peak": max(values), "end": values[-1]}

    waiting = column(lambda s: (s["pools"].get("provider") or {}).get("waiting"))
    active = column(lambda s: (s["pools"].get("provider") or {}).get("active"))
    translation = column(lambda s: (s["pools"].get("translation") or {}).get("active"))
    return {
        "samples": len(series),
        "rss_bytes": summary(column(lambda s: s["rss_bytes"])),
        "threads": summary(column(lambda s: s["threads"])),
        "asyncio_tasks": summary(column(lambda s: s["asyncio_tasks"])),
        "loop_lag_ms": {
            "p99_peak": max(column(lambda s: s["loop_lag_ms"]["p99"]), default=None),
            "max_peak": max(column(lambda s: s["loop_lag_ms"]["max"]), default=None),
        },
        "pools": {
            "provider_active_peak": max(active, default=None),
            "provider_waiting_peak": max(waiting, default=None),
            "translation_active_peak": max(translation, default=None),
        },
        "cleanup_tasks": summary(column(lambda s: s["cleanup_tasks"])),
    }


def validate(report: dict[str, Any]) -> list[str]:
    """Problems with a report's shape; empty if it is well formed."""
    problems = []
    for key, kind in (
        ("schema_version", int),
        ("kind", str),
        ("scenario", str),
        ("config", dict),
        ("environment", dict),
        ("runs", list),
        ("summary", dict),
        ("generated_at", str),
    ):
        if not isinstance(report.get(key), kind):
            problems.append(f"{key}: missing or not {kind.__name__}")
    if report.get("schema_version") != SCHEMA_VERSION:
        problems.append(f"schema_version must be {SCHEMA_VERSION}")
    if report.get("kind") != "synthetic":
        problems.append("kind must be 'synthetic': stand-in providers only")
    for env_key in ("platform", "python", "cpu_count", "database"):
        if env_key not in report.get("environment", {}):
            problems.append(f"environment.{env_key} missing")
    for n, run in enumerate(report.get("runs") or []):
        for key, expected in RUN_KEYS.items():
            if key not in run:
                problems.append(f"runs[{n}].{key} missing")
            elif not isinstance(run[key], expected):
                problems.append(f"runs[{n}].{key} has the wrong type")
        for name in LATENCIES:
            stats = (run.get("latency_ms") or {}).get(name)
            if not isinstance(stats, dict) or set(stats) != {"count", "p50", "p95", "p99", "max"}:
                problems.append(f"runs[{n}].latency_ms.{name} malformed")
        for key in SERVER_KEYS:
            if key not in (run.get("server") or {}):
                problems.append(f"runs[{n}].server.{key} missing")
        for key in LEFTOVER_KEYS:
            if key not in (run.get("leftovers") or {}):
                problems.append(f"runs[{n}].leftovers.{key} missing")
    return problems


def summarize(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Per session count: the median and range of key figures across repeats."""
    out: dict[str, Any] = {}
    for sessions in sorted({r["sessions"] for r in runs}):
        group = [r for r in runs if r["sessions"] == sessions]

        def spread(get: Any, group: list[dict[str, Any]] = group) -> dict[str, Any] | None:
            values = [v for r in group if (v := get(r)) is not None]
            if not values:
                return None
            return {
                "median": round(statistics.median(values), 1),
                "min": min(values),
                "max": max(values),
            }

        out[str(sessions)] = {
            "repeats": len(group),
            "audio_pace_pct": spread(lambda r: r["audio_pace_pct"]),
            "generator_cpu_pct": spread(lambda r: r["generator_cpu_pct"]),
            "transcript_p95_ms": spread(lambda r: r["latency_ms"]["transcript"]["p95"]),
            "transcript_p99_ms": spread(lambda r: r["latency_ms"]["transcript"]["p99"]),
            "first_audio_p95_ms": spread(lambda r: r["latency_ms"]["first_audio"]["p95"]),
            "suggestion_p95_ms": spread(lambda r: r["latency_ms"]["suggestion"]["p95"]),
            "translation_p95_ms": spread(lambda r: r["latency_ms"]["translation"]["p95"]),
            "recovery_p95_ms": spread(lambda r: r["latency_ms"]["recovery"]["p95"]),
            "storm_reconnect_p95_ms": spread(lambda r: r["latency_ms"]["storm_reconnect"]["p95"]),
            "loop_lag_p99_peak_ms": spread(lambda r: r["server"]["loop_lag_ms"]["p99_peak"]),
            "threads_peak": spread(lambda r: r["server"]["threads"]["peak"]),
            "provider_waiting_peak": spread(
                lambda r: r["server"]["pools"]["provider_waiting_peak"]
            ),
            "rss_peak_mb": spread(
                lambda r: (
                    None
                    if r["server"]["rss_bytes"]["peak"] is None
                    else round(r["server"]["rss_bytes"]["peak"] / 2**20, 1)
                )
            ),
            "errors_total": spread(lambda r: sum(r["errors"].values())),
            "leftovers_clean": all(clean(r["leftovers"]) for r in group),
        }
    return out


def clean(leftovers: dict[str, Any]) -> bool:
    """Nothing left behind after every page hung up. Unknown counts as not clean."""
    return all(leftovers.get(k) == 0 for k in LEFTOVER_KEYS if k != "asyncio_tasks_added") and (
        leftovers.get("asyncio_tasks_added") is not None and leftovers["asyncio_tasks_added"] <= 0
    )


def auto_bucket(run_s: float) -> float:
    """About twenty buckets per run, between 5 and 60 seconds wide."""
    return float(max(5, min(60, round(run_s / 20))))


def _get(snap: dict[str, Any] | None, *path: str) -> Any:
    for key in path:
        if not isinstance(snap, dict):
            return None
        snap = snap.get(key)
    return snap


def timeseries(
    series: list[dict[str, Any]],
    events: dict[str, list[list[float]]],
    markers_sent: list[float],
    markers_lost: list[float],
    generator_lag: list[list[float]],
    sessions: int,
    run_s: float,
    bucket_s: float,
) -> dict[str, Any]:
    """The run cut into fixed-width buckets. Times are seconds after t0.

    Server counters are cumulative, so a bucket's figure is the change between
    the last sample before it and the last sample in it. A transcript belongs to
    the bucket its marker was sent in; other events to the bucket they happened in.
    """
    count = max(1, int(-(-run_s // bucket_s)))
    buckets = []
    for i in range(count):
        a, b = i * bucket_s, min((i + 1) * bucket_s, run_s)
        inside = [s for s in series if a <= s["t"] < b]
        before = [s for s in series if s["t"] < a]
        prev = before[-1] if before else None
        last = inside[-1] if inside else None

        def delta(*path: str, prev: Any = prev, last: Any = last) -> float | None:
            x, y = _get(prev, *path), _get(last, *path)
            return None if x is None or y is None else round(y - x, 4)

        def peak(*path: str, inside: list[dict[str, Any]] = inside) -> float | None:
            values = [v for s in inside if (v := _get(s, *path)) is not None]
            return max(values) if values else None

        span = (last["t"] - prev["t"]) if prev and last else None
        frames = delta("standin_frames")
        expected = sessions * span / 0.032 if span and sessions else None
        ticks = delta("lag_ticks", "total")
        audio = {
            stage: delta("audio", stage)
            for stage in ("received", "dropped", "sent", "gap", "muted")
        }
        forwarded = (audio["sent"] or 0) + (audio["gap"] or 0)
        send_s = delta("audio_send_s")
        sent_here = sum(1 for t in markers_sent if a <= t < b)
        lost_here = sum(1 for t in markers_lost if a <= t < b)
        lag_here = [lag for t, lag in generator_lag if a <= t < b]
        buckets.append(
            {
                "start_s": a,
                "end_s": b,
                "pace_pct": round(frames / expected * 100, 1)
                if frames is not None and expected
                else None,
                "markers_sent": sent_here,
                "markers_lost": lost_here,
                "markers_lost_pct": round(lost_here / sent_here * 100, 1) if sent_here else None,
                "transcript_ms": latency(
                    [lat for t, lat in events.get("transcript", []) if a <= t < b]
                ),
                "first_audio_ms": latency(
                    [lat for t, lat in events.get("first_audio", []) if a <= t < b]
                ),
                "suggestion_ms": latency(
                    [lat for t, lat in events.get("suggestion", []) if a <= t < b]
                ),
                "audio_frames": audio,
                "audio_pump_resets": delta("audio_pump_resets"),
                "audio_skipped_ticks": delta("audio_skipped_ticks"),
                "audio_send_ms_avg": round(send_s / forwarded * 1000, 3)
                if send_s is not None and forwarded
                else None,
                "audio_queue_peak": peak("audio_queue"),
                "audio_queue_max_peak": peak("audio_queue_max"),
                "loop_lag": {
                    "ticks": ticks,
                    **{
                        f"{name}_pct": (
                            round(d / ticks * 100, 2)
                            if ticks and (d := delta("lag_ticks", name)) is not None
                            else None
                        )
                        for name, _ in LAG_THRESHOLDS
                    },
                    "window_p99_peak_ms": peak("loop_lag_ms", "p99"),
                    "window_max_peak_ms": peak("loop_lag_ms", "max"),
                },
                "rss_mb_peak": round(r / 2**20, 1)
                if (r := peak("rss_bytes")) is not None
                else None,
                "threads_peak": peak("threads"),
                "asyncio_tasks_peak": peak("asyncio_tasks"),
                "provider_active_peak": peak("pools", "provider", "active"),
                "provider_waiting_peak": peak("pools", "provider", "waiting"),
                "cleanup_tasks_peak": peak("cleanup_tasks"),
                "standin_lag_ms_peak": peak("standin_lag_ms"),
                "generator_lag_ms": {
                    "p99": round(percentile(lag_here, 0.99) * 1000, 1) if lag_here else None,
                    "max": round(max(lag_here) * 1000, 1) if lag_here else None,
                },
            }
        )
    return {"bucket_s": bucket_s, "buckets": buckets}


def profile_summary(profile: dict[str, Any], folder: Any) -> dict[str, Any]:
    """Where the event-loop thread spent its busy samples, and what grew."""
    inclusive: Counter[str] = Counter()
    own: Counter[str] = Counter()
    path = folder / "stacks.collapsed"
    if path.exists():
        for line in path.read_text("utf-8").splitlines():
            stack, _, n = line.rpartition(" ")
            frames = stack.split(";")
            own[frames[-1]] += int(n)
            for frame in set(frames):
                inclusive[frame] += int(n)
    busy = max(1, sum(own.values()))
    marks = profile.get("marks") or []
    growth = []
    if len(marks) >= 2:
        first, last = marks[0]["objects"], marks[-1]["objects"]
        growth = sorted(
            ((name, last.get(name, 0) - first.get(name, 0)) for name in set(first) | set(last)),
            key=lambda item: -item[1],
        )[:20]
    return {
        "samples": profile.get("samples"),
        "busy_share": profile.get("busy_share"),
        "busy_timeline": profile.get("timeline"),
        "top_own": [[name, round(n / busy * 100, 1)] for name, n in own.most_common(20)],
        "top_inclusive": [
            [name, round(n / busy * 100, 1)] for name, n in inclusive.most_common(30)
        ],
        "object_growth": growth,
        "marks": [{k: m[k] for k in m if k != "objects"} for m in marks],
        "memory_growth": profile.get("memory_growth"),
        "folder": str(folder),
    }
