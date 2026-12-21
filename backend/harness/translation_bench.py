"""Synthetic load on the server's translation service: no provider, no network.

    uv run python -m harness.translation_bench            # writes harness/reports/translation-bench-synthetic.json

The translator is a stand-in whose delays and failures come from a seeded random
generator, so a run measures **this server's** limits, timeouts, back-pressure and
circuit breaker, not any provider. Real-provider latency comes only from
`translation_eval --system provider`, which is run by hand.

Scenarios:
    steady    offered load the service can carry
    overload  more than `TRANSLATION_MAX_CONCURRENT` can carry: the excess must be
              refused as `busy` at once, not queued
    breaker   a provider that fails every request, then recovers
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.errors import ProviderError
from app.core.resilience import CircuitBreaker
from app.integrations.chat import Completion
from app.integrations.translation import ModelTranslator, Translated
from app.services.translation import GRACE_S, TranslationService

DEFAULT_OUT = Path(__file__).resolve().parent / "reports" / "translation-bench-synthetic.json"
TEXT = "कल 10 बजे आइए"


@dataclass(frozen=True)
class Scenario:
    name: str
    requests: int
    rate_per_s: float  # offered load, evenly spaced
    min_ms: float
    max_ms: float
    failure_rate: float
    slow_rate: float  # share that takes longer than the timeout
    timeout_s: float = 0.5
    max_concurrent: int = 4


class StandIn:
    """Seeded delays and failures. Thread-safe: it runs on the service's threads."""

    def __init__(self, scenario: Scenario, seed: int) -> None:
        self._random = random.Random(seed)
        self._lock = threading.Lock()
        self._scenario = scenario

    def available(self) -> bool:
        return True

    def translate(self, text: str, source: str, target: str, timeout_s: float) -> Translated:
        s = self._scenario
        with self._lock:
            slow = self._random.random() < s.slow_rate
            fail = self._random.random() < s.failure_rate
            delay = self._random.uniform(s.min_ms, s.max_ms) / 1000
        time.sleep(timeout_s + GRACE_S + 0.3 if slow else delay)
        if fail:
            return Translated("failed", reason="provider")
        return Translated("ok", "Come tomorrow at 10")


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))], 1)


async def run_load(scenario: Scenario, seed: int = 7) -> dict[str, Any]:
    settings = Settings(
        jwt_secret="x" * 32,
        translation_enabled=True,
        translation_timeout_s=scenario.timeout_s,
        translation_max_concurrent=scenario.max_concurrent,
    )
    service = TranslationService(settings, StandIn(scenario, seed))
    outcomes: Counter[str] = Counter()
    latencies: dict[str, list[float]] = {}
    peak_busy = 0

    async def one() -> None:
        nonlocal peak_busy
        started = time.monotonic()
        result = await service.translate(TEXT, "hi", "en")
        peak_busy = max(peak_busy, service.busy)
        key = result.status if result.status == "ok" else f"{result.status}:{result.reason}"
        outcomes[key] += 1
        latencies.setdefault(key, []).append((time.monotonic() - started) * 1000)

    started = time.monotonic()
    tasks = []
    for _ in range(scenario.requests):
        tasks.append(asyncio.create_task(one()))
        await asyncio.sleep(1 / scenario.rate_per_s)
    await asyncio.gather(*tasks)
    elapsed = time.monotonic() - started
    # Let abandoned threads finish so the next scenario starts clean.
    while service.busy:  # noqa: ASYNC110 - a counter set from worker threads; no event to await
        await asyncio.sleep(0.05)
    service.close()
    n = scenario.requests
    return {
        "scenario": scenario.__dict__,
        "seed": seed,
        "elapsed_s": round(elapsed, 2),
        "outcomes": dict(sorted(outcomes.items())),
        "rates": {
            "ok": round(outcomes["ok"] / n, 3),
            "timeout": round(outcomes["failed:timeout"] / n, 3),
            "failed": round(outcomes["failed:provider"] / n, 3),
            "busy": round(outcomes["skipped:busy"] / n, 3),
        },
        "throughput_ok_per_s": round(outcomes["ok"] / elapsed, 2),
        "latency_ms": {
            key: {"p50": _percentile(values, 0.5), "p95": _percentile(values, 0.95)}
            for key, values in sorted(latencies.items())
        },
        "max_threads_busy_seen": peak_busy,
        "thread_limit": scenario.max_concurrent,
    }


class Failing:
    """A chat provider that fails until told to recover."""

    def __init__(self) -> None:
        self.healthy = False
        self.calls = 0

    def complete(self, messages: Any, max_tokens: int, timeout_s: float) -> Completion:
        self.calls += 1
        if not self.healthy:
            raise ProviderError("llm", "HTTP 503", retryable=False)
        return Completion('{"translation": "Come tomorrow at 10"}')


def run_breaker(cooldown_s: float = 0.3) -> dict[str, Any]:
    provider = Failing()
    translator = ModelTranslator(lambda: provider, CircuitBreaker("translate", 5, cooldown_s))
    sequence = [translator.translate(TEXT, "hi", "en", 2).status for _ in range(8)]
    sent_while_failing = provider.calls
    time.sleep(cooldown_s + 0.05)
    provider.healthy = True
    after = [translator.translate(TEXT, "hi", "en", 2).status for _ in range(2)]
    return {
        "threshold": 5,
        "cooldown_s": cooldown_s,
        "while_failing": sequence,
        "requests_sent_while_failing": sent_while_failing,
        "after_cooldown_and_recovery": after,
    }


def run_all(quick: bool = False) -> dict[str, Any]:
    scale = 0.2 if quick else 1.0
    scenarios = [
        Scenario("steady", int(200 * scale), 10, 50, 250, 0.05, 0.02),
        Scenario("overload", int(200 * scale), 60, 200, 400, 0.0, 0.0),
    ]
    return {
        "kind": "synthetic",
        "note": "Stand-in translator with seeded delays; measures this server's limits, not a provider.",
        "load": [asyncio.run(run_load(s)) for s in scenarios],
        "breaker": run_breaker(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Synthetic translation load benchmark.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args(argv)
    report = run_all(args.quick)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    json.dump(report, sys.stdout, indent=2)
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
