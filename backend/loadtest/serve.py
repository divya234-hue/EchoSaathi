"""The real server, with provider addresses pointed at the stand-ins.

    python -m loadtest.serve <provider url> <port> '<translation json or null>'

Only the speech addresses change, and the language-model address comes from
LLM_BASE_URL. With translation, the translator is a stand-in with configurable
latency and failures; the service around it (limits, threads, timeouts) is the
real one. Never reads backend/.env.

Profiling, for diagnosis runs only (off unless the orchestrator asks):
  LOADTEST_PROFILE_DIR   where results go; turns on a stack sampler that looks at
                         the event-loop thread every 10 ms, and two routes:
                         POST /__loadtest/profile/mark?label=x   object counts (and a
                              memory snapshot with tracemalloc) at that moment
                         POST /__loadtest/profile/dump           write everything
  LOADTEST_TRACEMALLOC=1 also trace allocations (slow: never in a timing run)
  LOADTEST_TIMER_1MS=1   Windows only: ask for 1 ms timer resolution in this server
                         process (timeBeginPeriod), to test the effect of timer
                         granularity on audio forwarding. Ends with the process.
"""

from __future__ import annotations

import gc
import json
import os
import random
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

from aiohttp import web


class MockTranslator:
    """Answers after a delay, or fails at a configured rate. Thread-safe."""

    def __init__(self, latency_ms: float, failure_rate: float, seed: int = 7) -> None:
        self.latency_s = latency_ms / 1000
        self.failure_rate = failure_rate
        self._random = random.Random(seed)
        self._lock = threading.Lock()

    def available(self) -> bool:
        return True

    def translate(self, text: str, source: str, target: str, timeout_s: float) -> Any:
        from app.integrations.translation import Translated

        with self._lock:
            fail = self._random.random() < self.failure_rate
        time.sleep(self.latency_s)
        if fail:
            return Translated("failed", reason="provider")
        return Translated("ok", "Come tomorrow at 10" if target == "en" else "कल 10 बजे आइए")


IDLE = ("_poll", "select", "GetQueuedCompletionStatus")  # the loop waiting for I/O


class StackSampler(threading.Thread):
    """Samples the event-loop thread's Python stack every `interval_s` seconds.

    Counts collapsed stacks (outermost first, flame-graph format). A sample whose
    innermost frame is the loop's I/O wait counts as idle.
    """

    def __init__(self, target: int, interval_s: float = 0.01, depth: int = 30) -> None:
        super().__init__(name="loadtest-stack-sampler", daemon=True)
        self.target, self.interval_s, self.depth = target, interval_s, depth
        self.stacks: Counter[str] = Counter()
        self.samples = self.idle = 0
        self.timeline: list[list[float]] = []  # [time, busy share] once a second
        self._stop = threading.Event()

    def run(self) -> None:
        second, busy, total = time.time(), 0, 0
        while not self._stop.wait(self.interval_s):
            frame = sys._current_frames().get(self.target)
            if frame is None:
                continue
            names: list[str] = []
            while frame is not None and len(names) < self.depth:
                code = frame.f_code
                names.append(f"{Path(code.co_filename).name}:{code.co_name}")
                frame = frame.f_back
            self.samples += 1
            total += 1
            if names and names[0].split(":")[1] in IDLE:
                self.idle += 1
            else:
                busy += 1
                self.stacks[";".join(reversed(names))] += 1
            if time.time() - second >= 1.0:
                self.timeline.append([round(time.time(), 1), round(busy / max(total, 1), 3)])
                second, busy, total = time.time(), 0, 0

    def stop(self) -> None:
        self._stop.set()


class Profiler:
    def __init__(self, folder: Path, trace_memory: bool) -> None:
        self.folder = folder
        self.folder.mkdir(parents=True, exist_ok=True)
        self.sampler = StackSampler(threading.main_thread().ident or 0)
        self.trace_memory = trace_memory
        self.marks: list[dict[str, Any]] = []
        self.snapshots: list[tuple[str, Any]] = []
        if trace_memory:
            import tracemalloc

            tracemalloc.start(12)

    def start(self) -> None:
        self.sampler.start()

    async def mark(self, request: web.Request) -> web.Response:
        label = request.query.get("label", f"mark{len(self.marks)}")[:40]
        gc.collect()
        types = Counter(type(o).__name__ for o in gc.get_objects())
        entry: dict[str, Any] = {"label": label, "t": time.time(), "objects": dict(types)}
        if self.trace_memory:
            import tracemalloc

            self.snapshots.append((label, tracemalloc.take_snapshot()))
            entry["traced_bytes"] = tracemalloc.get_traced_memory()[0]
        self.marks.append(entry)
        return web.json_response({"label": label})

    async def dump(self, _request: web.Request) -> web.Response:
        s = self.sampler
        with open(self.folder / "stacks.collapsed", "w", encoding="utf-8") as out:
            for stack, n in s.stacks.most_common():
                out.write(f"{stack} {n}\n")
        summary: dict[str, Any] = {
            "samples": s.samples,
            "idle": s.idle,
            "busy_share": round(1 - s.idle / s.samples, 3) if s.samples else None,
            "timeline": s.timeline,
            "marks": self.marks,
        }
        if len(self.snapshots) >= 2:
            (first_label, first), (last_label, last) = self.snapshots[0], self.snapshots[-1]
            growth = last.compare_to(first, "traceback")
            summary["memory_growth"] = {
                "from": first_label,
                "to": last_label,
                "top": [
                    {
                        "size_diff": stat.size_diff,
                        "count_diff": stat.count_diff,
                        "traceback": [
                            f"{Path(f.filename).name}:{f.lineno}" for f in stat.traceback
                        ][-6:],
                    }
                    for stat in growth[:40]
                ],
            }
        (self.folder / "profile.json").write_text(json.dumps(summary, indent=1), "utf-8")
        return web.json_response({"written": True})


def main(provider: str, port: int, translation: dict[str, Any] | None) -> None:
    import stt
    import tts
    from app.context import CONTEXT
    from app.core.config import Settings
    from app.main import CONNECTION_SHUTDOWN_S, make_app

    stt.URL = provider.replace("http", "ws") + "/stt"
    tts.BASE = provider
    tts.CACHE_DIR = tempfile.mkdtemp()
    app = make_app(Settings.from_env())
    service = app[CONTEXT].translation
    if translation is not None and service is not None:
        service.translator = MockTranslator(
            float(translation.get("latency_ms", 0)), float(translation.get("failure_rate", 0))
        )
    if os.environ.get("LOADTEST_TIMER_1MS") == "1" and sys.platform == "win32":
        import ctypes

        ctypes.WinDLL("winmm").timeBeginPeriod(1)
    folder = os.environ.get("LOADTEST_PROFILE_DIR")
    if folder:
        profiler = Profiler(Path(folder), os.environ.get("LOADTEST_TRACEMALLOC") == "1")
        app.router.add_post("/__loadtest/profile/mark", profiler.mark)
        app.router.add_post("/__loadtest/profile/dump", profiler.dump)
        profiler.start()
    web.run_app(
        app,
        host="127.0.0.1",
        port=port,
        print=None,
        access_log=None,
        shutdown_timeout=CONNECTION_SHUTDOWN_S,
    )


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]), json.loads(sys.argv[3]))
