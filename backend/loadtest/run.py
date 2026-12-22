"""Synthetic load test: the real server, stand-in providers, separate load generators.

    uv run python -m loadtest.run                                  # baseline: 10, 25, 50
    uv run python -m loadtest.run --scenario full-stack --repeat 3 --out results.json
    uv run python -m loadtest.run --scenario baseline --sessions 25 --duration 30
    uv run python -m loadtest.run --list

Scenarios live in loadtest/scenarios.json. Every provider is a local stand-in, so
real provider latency, quality and rate limits are not part of any result. Each
run gets a fresh database, stand-in process and server process; load comes from
one or more generator processes. The server's own runtime figures are read from
/metrics once a second. See docs/TESTING.md for what each figure means.

Never reads backend/.env: child processes get a scrubbed environment with
throwaway settings, and the provider keys they get are placeholders.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from loadtest import config as scenarios  # noqa: E402
from loadtest import report  # noqa: E402
from loadtest.database import LoadDatabase  # noqa: E402

METRICS_TOKEN = "loadtest-metrics"
JWT_SECRET = "loadtest-jwt-secret-" + "x" * 32  # throwaway: this run's database only
PASSWORD = "load test password"
START_MARGIN_S = 3.0  # generators start their clocks together, this long after launch
CLEAN_WAIT_S = 30.0  # longest wait for leftovers to clear after the last page hangs up


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def git_state() -> dict[str, Any]:
    def git(*args: str) -> str | None:
        try:
            done = subprocess.run(
                ["git", *args], cwd=BACKEND, capture_output=True, text=True, timeout=10
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout.strip() if done.returncode == 0 else None

    status = git("status", "--porcelain")
    return {"commit": git("rev-parse", "HEAD"), "dirty": None if status is None else bool(status)}


def timer_resolution_ms() -> float | None:
    """Windows: the system timer resolution right now. Other programs can change it."""
    if sys.platform != "win32":
        return None
    import ctypes

    coarsest, finest, current = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_ulong()
    ctypes.WinDLL("ntdll").NtQueryTimerResolution(
        ctypes.byref(coarsest), ctypes.byref(finest), ctypes.byref(current)
    )
    return current.value / 10000


def environment(database: dict[str, Any], generators: int) -> dict[str, Any]:
    return {
        "platform": f"{platform.system()} {platform.release()}",
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "python": platform.python_version(),
        "git": git_state(),
        "database": database,
        "generators": generators,
        "providers": "local stand-ins (no real provider calls)",
        "topology": "server, stand-ins and generators on one machine",
    }


async def register(url: str, count: int, history: bool) -> list[str]:
    """Users of this run's own database; returns one access token each."""
    from app.core.config import Settings
    from app.db.engine import Database
    from app.services.auth import AuthService

    settings = Settings.from_env(
        {
            "DATABASE_URL": url,
            "JWT_SECRET": JWT_SECRET,
            "AUTH_REQUIRED": "1",
            "ACCESS_TOKEN_TTL_S": "3600",
        }
    )
    database = Database(settings.database_url)
    auth = AuthService(database, settings)
    try:

        async def one(n: int) -> str:
            user = await auth.create_user(f"load{n}@example.com", PASSWORD)
            if history:
                await auth.set_save_history(user.id, True)
            return (await auth.login(f"load{n}@example.com", PASSWORD)).access_token

        return list(await asyncio.gather(*(one(n) for n in range(count))))
    finally:
        await database.close()


class Children:
    """Child processes of one run, always stopped."""

    def __init__(self) -> None:
        self.processes: list[subprocess.Popen[str]] = []

    def start(self, args: list[str], env: dict[str, str], **kwargs: Any) -> subprocess.Popen[str]:
        process = subprocess.Popen(
            [sys.executable, *args], cwd=BACKEND, env=env, text=True, encoding="utf-8", **kwargs
        )
        self.processes.append(process)
        return process

    def stop(self) -> None:
        for process in self.processes:
            if process.poll() is None:
                process.terminate()
        for process in self.processes:
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


async def read_ready(process: subprocess.Popen[str], timeout: float = 30) -> int:
    assert process.stdout is not None
    line = await asyncio.wait_for(asyncio.to_thread(process.stdout.readline), timeout)
    if not line.startswith("READY "):
        raise RuntimeError("the stand-in process did not start")
    return int(line.split()[1])


class Server:
    def __init__(self, http: aiohttp.ClientSession, base: str) -> None:
        self.http, self.base = http, base

    async def wait_ready(self, process: subprocess.Popen[str], timeout: float = 60) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"the server exited early (code {process.returncode})")
            try:
                async with self.http.get(f"{self.base}/readyz") as response:
                    if response.status == 200:
                        return
            except aiohttp.ClientError:
                pass
            await asyncio.sleep(0.2)
        raise RuntimeError("the server did not become ready")

    async def snapshot(self) -> dict[str, Any] | None:
        headers = {"Authorization": f"Bearer {METRICS_TOKEN}"}
        try:
            async with self.http.get(
                f"{self.base}/metrics", headers=headers, timeout=aiohttp.ClientTimeout(total=5)
            ) as response:
                if response.status != 200:
                    return None
                text = await response.text()
        except (aiohttp.ClientError, TimeoutError):
            return None
        return report.server_snapshot(report.parse_metrics(text))


async def provider_stats(http: aiohttp.ClientSession, base: str) -> dict[str, Any]:
    async with http.get(f"{base}/control/stats") as response:
        return dict(await response.json())


async def poll(
    server: Server,
    http: aiohttp.ClientSession,
    provider: str,
    series: list[dict[str, Any]],
    stop: asyncio.Event,
) -> None:
    """Once a second: the server's runtime figures and the stand-in's frame count."""
    while not stop.is_set():
        snap = await server.snapshot()
        if snap is not None:
            snap["t"] = round(time.time(), 3)
            try:
                stats = await provider_stats(http, provider)
                snap["standin_frames"] = stats["frames"]
                snap["standin_lag_ms"] = stats.get("lag_max_ms")
            except (aiohttp.ClientError, TimeoutError):
                snap["standin_frames"] = snap["standin_lag_ms"] = None
            series.append(snap)
        try:
            await asyncio.wait_for(stop.wait(), 1.0)
        except TimeoutError:
            pass


async def run_generator(
    children: Children, env: dict[str, str], plan: dict[str, Any]
) -> dict[str, Any]:
    process = children.start(
        ["-m", "loadtest.generator"],
        env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    out, _ = await asyncio.to_thread(process.communicate, json.dumps(plan))
    lines = [ln for ln in out.splitlines() if ln.startswith("{")]
    if process.returncode != 0 or not lines:
        return {"failed": True, "returncode": process.returncode}
    return dict(json.loads(lines[-1]))


async def at(when: float, action: Any) -> Any:
    await asyncio.sleep(max(0.0, when - time.time()))
    return await action()


def leftovers(final: dict[str, Any] | None, baseline: dict[str, Any] | None, open_stt: int) -> dict:
    def get(snap: dict[str, Any] | None, *path: str) -> Any:
        for key in path:
            if not isinstance(snap, dict):
                return None
            snap = snap.get(key)
        return snap

    pools = (final or {}).get("pools") or {}
    active = [p.get("active") for p in pools.values()]
    waiting = [p.get("waiting") for p in pools.values()]
    tasks, base_tasks = get(final, "asyncio_tasks"), get(baseline, "asyncio_tasks")

    def total(values: list[Any]) -> float | None:
        return None if not values or None in values else sum(values)

    return {
        "pages": get(final, "pages"),
        "provider_connections": open_stt,
        "pool_active": total(active),
        "pool_waiting": total(waiting),
        "cleanup_tasks": get(final, "cleanup_tasks"),
        "stt_sessions": get(final, "stt_sessions"),
        "asyncio_tasks_added": None if tasks is None or base_tasks is None else tasks - base_tasks,
    }


async def profile_call(
    http: aiohttp.ClientSession, base: str, action: str, label: str = ""
) -> None:
    try:
        async with http.post(
            f"{base}/__loadtest/profile/{action}",
            params={"label": label} if label else None,
            headers={"X-Requested-With": "echosaathi"},
            timeout=aiohttp.ClientTimeout(total=300),
        ) as response:
            await response.read()
    except (aiohttp.ClientError, TimeoutError):
        pass


async def one_run(
    cfg: dict[str, Any], sessions: int, repeat: int, raw_dir: Path | None = None
) -> dict[str, Any]:
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    timer_at_start = timer_resolution_ms()
    database = LoadDatabase(cfg["database"])
    children = Children()
    events: dict[str, Any] = {}
    url = await database.create()
    try:
        tokens = await register(url, sessions, cfg["history"])
        profile = cfg["profile"]
        profile_dir = (
            raw_dir / f"profile-{sessions}-r{repeat}" if profile and raw_dir is not None else None
        )
        profile_env = {}
        if cfg["server_timer_1ms"]:
            profile_env["LOADTEST_TIMER_1MS"] = "1"
        if profile_dir is not None:
            profile_env["LOADTEST_PROFILE_DIR"] = str(profile_dir)
            if profile.get("tracemalloc"):
                profile_env["LOADTEST_TRACEMALLOC"] = "1"
        provider_settings = {k: cfg[k] for k in ("stt", "tts", "llm")} | {"seed": cfg["seed"]}
        standins = children.start(
            ["-m", "loadtest.standins", json.dumps(provider_settings)],
            scenarios.child_env({}),
            stdout=subprocess.PIPE,
        )
        provider = f"http://127.0.0.1:{await read_ready(standins)}"
        port = free_port()
        server_env = scenarios.child_env(
            {
                "DATABASE_URL": url,
                "JWT_SECRET": JWT_SECRET,
                "AUTH_REQUIRED": "1",
                "METRICS_TOKEN": METRICS_TOKEN,
                "ACCESS_TOKEN_TTL_S": "3600",
                "GNANI_API_KEY": "loadtest-placeholder",
                "LLM_API_KEY": "loadtest-placeholder" if cfg["llm"] else "",
                "LLM_BASE_URL": f"{provider}/v1",
                "TRANSLATION_ENABLED": "1" if cfg["translation"] else "0",
                "LOG_LEVEL": "WARNING",
            }
            | profile_env
        )
        server_process = children.start(
            ["-m", "loadtest.serve", provider, str(port), json.dumps(cfg["translation"])],
            server_env,
        )
        connector = aiohttp.TCPConnector(limit=0)
        async with aiohttp.ClientSession(connector=connector) as http:
            # No keep-alive for metrics: an idle kept-alive connection holds a handler
            # task on the server, which would show up as a leftover task.
            metrics_http = aiohttp.ClientSession(connector=aiohttp.TCPConnector(force_close=True))
            server = Server(metrics_http, f"http://127.0.0.1:{port}")
            await server.wait_ready(server_process)
            baseline = await server.snapshot()
            series: list[dict[str, Any]] = []
            stop = asyncio.Event()
            poller = asyncio.create_task(poll(server, http, provider, series, stop))

            t0 = time.time() + START_MARGIN_S
            frames_before = (await provider_stats(http, provider))["frames"]
            target = "en" if cfg["stt"]["language"] == "hi" else "hi"
            per = -(-sessions // cfg["generators"])
            plans = [
                {
                    "id": g,
                    "server": server.base,
                    "tokens": tokens[g * per : (g + 1) * per],
                    "t0": t0,
                    "ramp_s": cfg["ramp_s"],
                    "duration_s": cfg["duration_s"],
                    "translation": bool(cfg["translation"]),
                    "target": target,
                    "storm": cfg["events"]["storm"],
                    "drop_at_s": cfg["events"]["provider_drop_at_s"],
                    "seed": cfg["seed"] + g,
                }
                for g in range(cfg["generators"])
            ]
            gen_env = scenarios.child_env({})
            scheduled = []
            ev = cfg["events"]
            if ev["provider_drop_at_s"] is not None:

                async def drop() -> Any:
                    async with http.post(f"{provider}/control/drop") as response:
                        return {"kind": "provider_drop", **await response.json()}

                scheduled.append(("provider_drop", at(t0 + ev["provider_drop_at_s"], drop)))
            if ev["db_slow"]:
                slow = ev["db_slow"]
                scheduled.append(
                    ("db_slow", at(t0 + slow["at_s"], lambda: database.slowdown(slow["seconds"])))
                )
            if ev["db_outage"]:
                out = ev["db_outage"]
                scheduled.append(
                    ("db_outage", at(t0 + out["at_s"], lambda: database.outage(out["seconds"])))
                )
            gen_task = asyncio.gather(*(run_generator(children, gen_env, p) for p in plans))
            if profile_dir is not None:
                # Object counts (and a memory snapshot) once every page is talking.
                warm = t0 + cfg["ramp_s"] + min(60.0, cfg["duration_s"] / 10)
                scheduled.append(
                    (
                        "profile_start",
                        at(warm, lambda: profile_call(metrics_http, server.base, "mark", "warm")),
                    )
                )
            event_results = await asyncio.gather(
                *(coro for _, coro in scheduled), return_exceptions=True
            )
            for (name, _), result in zip(scheduled, event_results, strict=True):
                events[name] = (
                    {"error": type(result).__name__}
                    if isinstance(result, BaseException)
                    else result
                )
            if ev["storm"]:
                events["storm"] = dict(ev["storm"])
            results = await gen_task
            ended = time.time()
            frames_after = (await provider_stats(http, provider))["frames"]

            # Leftovers: wait for cleanup (summaries, history saves) up to CLEAN_WAIT_S.
            await asyncio.sleep(cfg["settle_s"])
            clean_deadline = time.monotonic() + CLEAN_WAIT_S
            while True:
                final = await server.snapshot()
                stats = await provider_stats(http, provider)
                left = leftovers(final, baseline, stats["open_stt"])
                if report.clean(left) or time.monotonic() >= clean_deadline:
                    break
                await asyncio.sleep(1.0)
            seconds_to_clean = round(time.time() - ended, 1)
            if profile_dir is not None:
                await profile_call(metrics_http, server.base, "mark", "after")
                await profile_call(metrics_http, server.base, "dump")
            stop.set()
            await poller
            await metrics_http.close()
            conversations = await database.conversations() if cfg["history"] else None
    finally:
        described = database.describe()
        children.stop()
        await database.drop()

    ok = [r for r in results if not r.get("failed")]
    merged: dict[str, list[float]] = {name: [] for name in report.LATENCIES}
    events_at: dict[str, list[list[float]]] = {name: [] for name in report.LATENCIES}
    errors: dict[str, int] = {}
    translation: dict[str, int] = {}
    markers_sent: list[float] = []
    markers_lost: list[float] = []
    gen_lag: list[list[float]] = []
    for r in ok:
        for name, pairs in r["events"].items():
            events_at[name].extend(pairs)
            merged[name].extend(latency for _, latency in pairs)
        markers_sent.extend(r["markers_sent"])
        markers_lost.extend(r["markers_lost"])
        gen_lag.extend(r["lag"])
        for key, n in r["errors"].items():
            errors[key] = errors.get(key, 0) + n
        for key, n in r["translation"].items():
            translation[key] = translation.get(key, 0) + n
    failed_generators = len(results) - len(ok)
    if failed_generators:
        errors["generator_failed"] = failed_generators
    expected = sum(r["frames_expected"] for r in ok)
    sent = sum(r["frames_sent"] for r in ok)
    cpu = [r["cpu_pct"] for r in ok if r["cpu_pct"] is not None]
    opened = sum(r["sessions_opened"] for r in ok)
    load_window = [s for s in series if t0 <= s["t"] <= ended]
    run_s = cfg["ramp_s"] + cfg["duration_s"]
    bucket_s = cfg["bucket_s"] or report.auto_bucket(run_s)
    # A marker sent in the last few seconds may simply not have been answered yet.
    tail = run_s - report.LOST_GRACE_S
    timeseries = report.timeseries(
        series=[dict(snap, t=round(snap["t"] - t0, 3)) for snap in series],
        events=events_at,
        markers_sent=markers_sent,
        markers_lost=markers_lost,
        generator_lag=gen_lag,
        sessions=opened,
        run_s=run_s,
        bucket_s=bucket_s,
    )
    markers = {
        "sent": len(markers_sent),
        "answered": len(events_at["transcript"]),
        "lost": sum(1 for t in markers_lost if t < tail),
        "unanswered_at_end": sum(1 for t in markers_lost if t >= tail),
        "unmatched_transcripts": sum(r["unmatched_transcripts"] for r in ok),
        "duplicate_transcripts": sum(r["duplicate_transcripts"] for r in ok),
    }
    profile_summary = None
    if profile_dir is not None and (profile_dir / "profile.json").exists():
        profile_summary = report.profile_summary(
            json.loads((profile_dir / "profile.json").read_text("utf-8")), profile_dir
        )
    if raw_dir is not None:
        raw_dir.mkdir(parents=True, exist_ok=True)
        raw = {
            "t0": t0,
            "sessions": sessions,
            "repeat": repeat,
            "server_series": [dict(snap, t=round(snap["t"] - t0, 3)) for snap in series],
            "generators": ok,
        }
        (raw_dir / f"run-{sessions}-r{repeat}.json").write_text(json.dumps(raw), "utf-8")
    return {
        "repeat": repeat,
        "sessions": sessions,
        "duration_s": cfg["duration_s"],
        "started_at": started_at,
        "sessions_opened": opened,
        "latency_ms": {name: report.latency(values) for name, values in merged.items()},
        "audio_pace_pct": round((frames_after - frames_before) / expected * 100, 1)
        if expected
        else None,
        "generator_pace_pct": round(sent / expected * 100, 1) if expected else None,
        "generator_cpu_pct": max(cpu) if cpu else None,
        "errors": errors,
        "translation": translation,
        "provider": {
            "recovered": sum(r["recovered"] for r in ok),
            "storm_failed": sum(r["storm_failed"] for r in ok),
            "stand_in_counts": stats["counts"],
        },
        "server": report.peaks(load_window),
        "leftovers": left,
        "seconds_to_clean": seconds_to_clean,
        "history": {
            "enabled": cfg["history"],
            "conversations_saved": conversations,
            # Every call that ended: each first connection, plus each storm reconnect.
            "calls_ended": opened + len(merged["storm_reconnect"]),
        },
        "events": events,
        "database": described,
        "markers": markers,
        "host_timer_ms": {"start": timer_at_start, "end": timer_resolution_ms()},
        "server_timer_1ms": cfg["server_timer_1ms"],
        "timeseries": timeseries,
        "profile": profile_summary,
    }


def print_run(run: dict[str, Any]) -> None:
    lat = run["latency_ms"]

    def ms(name: str) -> str:
        s = lat[name]
        if not s["count"]:
            return "none"
        return f"p50 {s['p50']:.0f} / p95 {s['p95']:.0f} / p99 {s['p99']:.0f} ms (n={s['count']})"

    server = run["server"]
    print(f"\n{run['sessions']} sessions, repeat {run['repeat']}, {run['duration_s']:.0f} s")
    print(f"  opened {run['sessions_opened']}; admission {ms('admission')}")
    print(f"  audio pace {run['audio_pace_pct']}%; generator CPU {run['generator_cpu_pct']}%")
    for name in (
        "transcript",
        "first_audio",
        "suggestion",
        "translation",
        "recovery",
        "storm_reconnect",
    ):
        if lat[name]["count"]:
            print(f"  {name:<16} {ms(name)}")
    print(
        f"  threads peak {server['threads']['peak']}, provider waiting peak "
        f"{server['pools']['provider_waiting_peak']}, loop lag p99 peak "
        f"{server['loop_lag_ms']['p99_peak']} ms, RSS peak "
        f"{(server['rss_bytes']['peak'] or 0) / 2**20:.0f} MB"
    )
    m = run["markers"]
    print(
        f"  markers {m['sent']} sent, {m['answered']} answered, {m['lost']} lost"
        f" ({m['unanswered_at_end']} pending at the end)"
    )
    print(f"  errors {run['errors'] or 'none'}")
    ts = run["timeseries"]
    if len(ts["buckets"]) > 1:
        print(f"  over time ({ts['bucket_s']:g} s buckets): pace %, transcript p95 ms, lost %")
        for b in ts["buckets"]:
            print(
                f"    {b['start_s']:>6.0f} s  {b['pace_pct']!s:>6}  "
                f"{b['transcript_ms']['p95']!s:>8}  {b['markers_lost_pct']!s:>6}"
            )
    print(f"  leftovers {run['leftovers']} (after {run['seconds_to_clean']} s)")
    if run["history"]["enabled"]:
        h = run["history"]
        print(f"  history: {h['conversations_saved']} of {h['calls_ended']} calls saved")


async def main(options: argparse.Namespace) -> int:
    override: dict[str, Any] = {}
    cfg = scenarios.load(options.scenario)
    if options.sessions:
        override["sessions"] = options.sessions
    if options.duration:
        override["duration_s"] = options.duration
    if options.generators:
        override["generators"] = options.generators
    if override:
        raw = json.loads(scenarios.SCENARIOS.read_text(encoding="utf-8"))["scenarios"]
        cfg = scenarios.resolve(raw[options.scenario] | override)
    runs = []
    for sessions in cfg["sessions"]:
        for repeat in range(1, options.repeat + 1):
            raw_dir = Path(options.out).with_suffix(".raw") if options.out else None
            run = await one_run(cfg, sessions, repeat, raw_dir)
            print_run(run)
            runs.append(run)
    db_info = runs[0]["database"] if runs else {"kind": cfg["database"], "version": None}
    doc = {
        "schema_version": report.SCHEMA_VERSION,
        "kind": "synthetic",
        "scenario": options.scenario,
        "config": cfg,
        "environment": environment(db_info, cfg["generators"]),
        "runs": runs,
        "summary": report.summarize(runs),
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    problems = report.validate(doc)
    if options.out:
        Path(options.out).write_text(json.dumps(doc, indent=2, ensure_ascii=False), "utf-8")
        print(f"\nWrote {options.out}")
    if problems:
        print("Report problems: " + "; ".join(problems), file=sys.stderr)
        return 1
    return 0


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Synthetic load test with stand-in providers")
    parser.add_argument("--scenario", default="baseline")
    parser.add_argument("--sessions", "--calls", type=int, nargs="+")
    parser.add_argument("--duration", "--seconds", type=float)
    parser.add_argument("--generators", type=int)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--out", help="write the JSON report here")
    parser.add_argument("--list", action="store_true", help="list the scenarios")
    return parser.parse_args(argv)


if __name__ == "__main__":
    opts = parse()
    if opts.list:
        for name, s in json.loads(scenarios.SCENARIOS.read_text("utf-8"))["scenarios"].items():
            print(f"{name:<22} {s.get('description', '')}")
        raise SystemExit(0)
    raise SystemExit(asyncio.run(main(opts)))
