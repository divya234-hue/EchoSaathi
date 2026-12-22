"""Scenario settings: defaults, validation and the environment given to child processes."""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SCENARIOS = HERE / "scenarios.json"

DEFAULTS: dict[str, Any] = {
    "description": "",
    "sessions": [10],
    "duration_s": 20.0,
    # Connections are spread over this many seconds; 0 opens them all at once (a spike).
    "ramp_s": 0.5,
    "generators": 1,
    "database": "sqlite",  # or "postgres": needs LOADTEST_DATABASE_URL
    "history": False,
    "llm": None,  # {"latency_ms": 300, "failure_rate": 0.0}
    "translation": None,  # {"latency_ms": 150, "failure_rate": 0.0}
    "stt": {"latency_ms": 0, "failure_rate": 0.0, "language": "en"},
    "tts": {"latency_ms": 0, "failure_rate": 0.0},
    "events": {
        "provider_drop_at_s": None,
        "storm": None,  # {"at_s": 10, "jitter_s": 0}
        "db_slow": None,  # {"at_s": 8, "seconds": 5}: a lock on the users table
        "db_outage": None,  # {"at_s": 8, "seconds": 10}: no connections allowed
    },
    "settle_s": 3.0,
    "seed": 7,
    # Width of the time-series buckets; null picks about twenty per run (5 to 60 s).
    "bucket_s": None,
    # Diagnosis only: {"stacks": true, "tracemalloc": false}. Profiling slows the
    # server, so a profiled run is never a timing result.
    "profile": None,
    # Diagnosis only, Windows: run the server process at 1 ms timer resolution.
    "server_timer_1ms": False,
}

SECTION_KEYS = {
    "llm": {"latency_ms", "failure_rate"},
    "translation": {"latency_ms", "failure_rate"},
    "stt": {"latency_ms", "failure_rate", "language"},
    "tts": {"latency_ms", "failure_rate"},
    "events": {"provider_drop_at_s", "storm", "db_slow", "db_outage"},
}
EVENT_KEYS = {
    "storm": {"at_s", "jitter_s"},
    "db_slow": {"at_s", "seconds"},
    "db_outage": {"at_s", "seconds"},
}


class ScenarioError(ValueError):
    pass


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def resolve(override: dict[str, Any]) -> dict[str, Any]:
    """Defaults with the scenario on top, checked. Raises ScenarioError on anything odd."""
    unknown = set(override) - set(DEFAULTS)
    if unknown:
        raise ScenarioError(f"unknown setting(s): {', '.join(sorted(unknown))}")
    config = _merge(DEFAULTS, override)
    problems: list[str] = []
    for section, keys in SECTION_KEYS.items():
        value = config[section]
        if value is None:
            continue
        if not isinstance(value, dict):
            problems.append(f"{section} must be an object or null")
            continue
        if extra := set(value) - keys:
            problems.append(f"{section}: unknown setting(s) {', '.join(sorted(extra))}")
        for rate in ("failure_rate",):
            if rate in value and not 0 <= float(value[rate]) <= 1:
                problems.append(f"{section}.{rate} must be between 0 and 1")
        if "latency_ms" in value and float(value["latency_ms"]) < 0:
            problems.append(f"{section}.latency_ms must not be negative")
    for name, keys in EVENT_KEYS.items():
        event = config["events"].get(name)
        if event is None:
            continue
        if not isinstance(event, dict) or set(event) - keys or "at_s" not in event:
            problems.append(f"events.{name} needs at_s and only {', '.join(sorted(keys))}")
        elif not 0 <= float(event["at_s"]) < float(config["duration_s"]):
            problems.append(f"events.{name}.at_s must fall inside the run")
    drop = config["events"]["provider_drop_at_s"]
    if drop is not None and not 0 <= float(drop) < float(config["duration_s"]):
        problems.append("events.provider_drop_at_s must fall inside the run")
    if config["stt"].get("language") not in ("en", "hi"):
        problems.append("stt.language must be en or hi")
    if config["database"] not in ("sqlite", "postgres"):
        problems.append("database must be sqlite or postgres")
    needs_postgres = config["events"]["db_slow"] or config["events"]["db_outage"]
    if needs_postgres and config["database"] != "postgres":
        problems.append("database slowdown and outage need database: postgres")
    sessions = config["sessions"]
    if (
        not isinstance(sessions, list)
        or not sessions
        or not all(isinstance(n, int) and n >= 1 for n in sessions)
    ):
        problems.append("sessions must be a list of whole numbers of at least 1")
    if not isinstance(config["generators"], int) or config["generators"] < 1:
        problems.append("generators must be at least 1")
    if config["bucket_s"] is not None and float(config["bucket_s"]) <= 0:
        problems.append("bucket_s must be positive")
    profile = config["profile"]
    if profile is not None and (
        not isinstance(profile, dict) or set(profile) - {"stacks", "tracemalloc"}
    ):
        problems.append("profile may only set stacks and tracemalloc")
    if float(config["duration_s"]) <= 0:
        problems.append("duration_s must be positive")
    if problems:
        raise ScenarioError("; ".join(problems))
    return config


def load(name: str, path: Path = SCENARIOS) -> dict[str, Any]:
    scenarios = json.loads(path.read_text(encoding="utf-8"))["scenarios"]
    if name not in scenarios:
        raise ScenarioError(f"unknown scenario {name!r}: {', '.join(sorted(scenarios))}")
    return resolve(scenarios[name])


# Anything that looks like a credential or a provider setting stays out of the children,
# so a key exported in the shell can never reach a stand-in run.
_SECRET = re.compile(
    r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|^GNANI|^LLM_|^EXOTEL|^OPENAI|^ANTHROPIC"
    r"|^DATABASE_URL$|^TEST_DATABASE_URL$|^LOADTEST_DATABASE_URL$|^TRANSLATION_)",
    re.IGNORECASE,
)


def child_env(extra: dict[str, str], base: dict[str, str] | None = None) -> dict[str, str]:
    """The parent's environment without credentials or provider settings, plus `extra`."""
    source = os.environ if base is None else base
    env = {k: v for k, v in source.items() if not _SECRET.search(k)}
    env.update(extra)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env
