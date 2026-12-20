"""The end-of-call card, computed from the transcript alone."""

import json
from pathlib import Path
from typing import Any

from app.core.env import BACKEND_DIR

CACHE = BACKEND_DIR / "cache"
SUMMARY_CHARS = 60


def _shorten(text: str, limit: int = SUMMARY_CHARS) -> str:
    """One flat line, at most `limit` characters, ellipsis included."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def build_summary(
    lines: list[dict[str, Any]], started_at: float, ended_at: float
) -> dict[str, Any]:
    """The first, instant card.

    No model call: the same call always yields the same card, and it is the
    fallback if the model's better wording never comes.
    """
    caller = [str(ln.get("text") or "").strip() for ln in lines if ln.get("who") == "caller"]
    mine = [str(ln.get("text") or "").strip() for ln in lines if ln.get("who") == "me"]
    return {
        "who": _shorten(caller[0]) if caller and caller[0] else "unknown caller",
        "agreed": caller[-1] if caller and caller[-1] else "—",
        "next": mine[-1] if mine and mine[-1] else "no reply yet",
        "turns": len(caller),
        "duration_s": max(0, round(ended_at - started_at)),
    }


def merge_summary(base: dict[str, Any], better: dict[str, Any] | None) -> dict[str, Any]:
    """The model's non-empty fields over the extractive card."""
    merged = dict(base)
    for key in ("who", "agreed", "next"):
        value = (better or {}).get(key)
        if isinstance(value, str) and value.strip():
            merged[key] = value.strip()
    return merged


def write_summary(summary: dict[str, Any], folder: Path) -> Path:
    """Keep the last card on disk. Used only without accounts, on one person's machine."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "summary.json"
    tmp = path.with_name("summary.json.tmp")
    tmp.write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return path
