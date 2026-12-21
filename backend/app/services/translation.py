"""Transcript translation for the whole process: limits, threads and measurements.

A translation request blocks a thread for as long as the provider takes. These
threads are this service's own, never the default executor's: text-to-speech and
suggestions use that one, and a slow translation provider must not be able to
starve a spoken reply.

When every slot is in use a request is refused at once ("busy") instead of
queued: a translation that arrives after the conversation has moved on is no
help. A slot is given back when its thread finishes, not when the caller stops
waiting, so the number of threads busy with translation never exceeds the limit.

Nothing here logs or measures text, languages, users or conversations.
"""

import asyncio
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Literal

from app.core import telemetry
from app.core.config import Settings
from app.core.languages import TRANSLATABLE, base
from app.integrations.translation import (
    MAX_SOURCE_CHARS,
    ModelTranslator,
    Translated,
    Translator,
)

log = logging.getLogger(__name__)

# Past the provider's own deadline, how long to wait before giving up on the thread.
GRACE_S = 0.5

Status = Literal["ok", "failed", "skipped"]


@dataclass(frozen=True)
class Result:
    """What the page is told. `text` is set only when `status` is "ok"."""

    status: Status
    source: str | None
    target: str
    text: str | None = None
    # From telemetry.TRANSLATION_REASONS, plus "timeout" and "breaker_open".
    reason: str | None = None
    cached: bool = False


def _record(outcome: str, reason: str = "none") -> None:
    """Measurements must never break a translation: `record` does not raise, and
    anything else that could is caught here too."""
    try:
        telemetry.record("translations", a=outcome, b=reason)
    except Exception:  # pragma: no cover - record() already swallows its own faults
        log.debug("translation.record_failed")


def _record_latency(outcome: str, started: float) -> None:
    try:
        telemetry.record("translation_latency", telemetry.elapsed_ms(started), a=outcome)
    except Exception:  # pragma: no cover
        log.debug("translation.record_failed")


class TranslationService:
    def __init__(self, settings: Settings, translator: Translator | None = None) -> None:
        self.enabled = settings.translation_enabled
        self.languages: tuple[str, ...] = settings.translation_languages
        self.timeout_s = settings.translation_timeout_s
        self.max_concurrent = settings.translation_max_concurrent
        self.per_call = settings.translation_per_call
        self.translator: Translator = translator or ModelTranslator()
        self._threads: ThreadPoolExecutor | None = None
        self._busy = 0
        self._lock = threading.Lock()
        self._closed = False

    def available(self) -> bool:
        """Switched on by the operator and able to send a request."""
        if not self.enabled or self._closed:
            return False
        try:
            return bool(self.translator.available())
        except Exception:
            return False

    def target(self, code: str | None) -> str | None:
        """A configured target language from what the page sent, or None."""
        wanted = base(code)
        return wanted if wanted in self.languages else None

    @property
    def busy(self) -> int:
        with self._lock:
            return self._busy

    def _take(self) -> bool:
        with self._lock:
            if self._busy >= self.max_concurrent:
                return False
            self._busy += 1
            return True

    def _give_back(self) -> None:
        with self._lock:
            self._busy -= 1

    def _pool(self) -> ThreadPoolExecutor:
        if self._threads is None:
            self._threads = ThreadPoolExecutor(self.max_concurrent, thread_name_prefix="translate")
        return self._threads

    def skip_reason(self, text: str, source: str | None, target: str | None) -> str | None:
        """Why this line would not be sent at all, or None if it would."""
        if not text.strip():
            return "empty"
        if len(text) > MAX_SOURCE_CHARS:
            return "too_long"
        src = base(source)
        if target is None or target not in self.languages:
            return "unsupported"
        if src == target:
            return "same_language"
        if src is None or src not in self.languages or src not in TRANSLATABLE:
            return "unsupported"
        if not self.available():
            return "unavailable"
        return None

    def skipped(self, reason: str, source: str | None, target: str) -> Result:
        _record("skipped", reason)
        return Result("skipped", base(source), target, reason=reason)

    async def translate(self, text: str, source: str | None, target: str) -> Result:
        """Translate one transcript line. Never raises, except `CancelledError`."""
        text = " ".join(text.split())
        reason = self.skip_reason(text, source, target)
        if reason is not None:
            return self.skipped(reason, source, target)
        src = base(source)
        if src is None:  # skip_reason refuses an unknown source; this satisfies the types
            return self.skipped("unsupported", source, target)
        if not self._take():
            return self.skipped("busy", source, target)
        started = time.monotonic()

        def work() -> Translated:
            try:
                return self.translator.translate(text, src, target, self.timeout_s)
            except Exception:
                return Translated("failed", reason="provider")

        try:
            submitted = self._pool().submit(work)
        except RuntimeError:  # the pool was shut down: the server is stopping
            self._give_back()
            return self.skipped("unavailable", source, target)
        # Given back when the thread is free again (or the work was dropped unstarted),
        # never when this coroutine stops waiting.
        submitted.add_done_callback(lambda _: self._give_back())
        future = asyncio.wrap_future(submitted)
        try:
            done = await asyncio.wait_for(future, self.timeout_s + GRACE_S)
        except TimeoutError:
            _record("timeout")
            _record_latency("timeout", started)
            log.warning("translation.failed", extra={"reason": "timeout"})
            return Result("failed", src, target, reason="timeout")
        if done.status == "ok":
            _record("ok")
            _record_latency("ok", started)
            return Result("ok", src, target, text=done.text)
        if done.status == "breaker_open":
            _record("breaker_open")
            return Result("failed", src, target, reason="breaker_open")
        outcome = "timeout" if done.status == "timeout" else "failed"
        reason = "timeout" if outcome == "timeout" else (done.reason or "provider")
        _record(outcome, "none" if outcome == "timeout" else reason)
        _record_latency(outcome, started)
        log.warning("translation.failed", extra={"reason": reason})
        return Result("failed", src, target, reason=reason)

    def close(self) -> None:
        """Refuse new work and let running threads finish without waiting for them."""
        self._closed = True
        if self._threads is not None:
            self._threads.shutdown(wait=False, cancel_futures=True)
