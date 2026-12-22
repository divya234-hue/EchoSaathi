"""Windows: ask for 1 ms timer resolution while the server runs.

Without it, the event loop on Windows wakes on a 15.6 ms grid. The talk-mode
audio pump then wakes about 8 ms late on average, which is just too late for
it to keep its 32 ms cadence, so audio queues up and transcripts fall behind.
With 1 ms resolution the pump wakes within about 2 ms.

The request is held by this process only and Windows drops it when the process
ends; on Windows 10 2004 and later it does not change other processes' timers.
Other platforms are left alone: neither Windows call is made.
"""

import ctypes
import logging
import sys
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

PERIOD_MS = 1
TIMERR_NOERROR = 0


def _platform() -> str:
    return sys.platform


def _winmm() -> Any:
    if sys.platform == "win32":
        return ctypes.WinDLL("winmm")
    raise OSError("winmm is only available on Windows")


class TimerResolution:
    """One 1 ms request: `acquire` once, then `release` exactly once if it was granted."""

    def __init__(self, platform: str | None = None, load: Callable[[], Any] | None = None) -> None:
        self._windows = (platform or _platform()) == "win32"
        self._load = load or _winmm
        self._winmm: Any = None

    @property
    def held(self) -> bool:
        return self._winmm is not None

    def acquire(self) -> bool:
        """Ask for 1 ms resolution. Never raises; False if not granted or not Windows."""
        if not self._windows or self.held:
            return self.held
        try:
            winmm = self._load()
            code = winmm.timeBeginPeriod(PERIOD_MS)
        except (OSError, AttributeError) as exc:
            log.warning("timer.resolution_unavailable", extra={"error": type(exc).__name__})
            return False
        if code != TIMERR_NOERROR:
            log.warning("timer.resolution_refused", extra={"code": code, "period_ms": PERIOD_MS})
            return False
        self._winmm = winmm
        log.info("timer.resolution_requested", extra={"period_ms": PERIOD_MS})
        return True

    def release(self) -> None:
        """Give the request back. Never raises; does nothing if nothing is held."""
        winmm, self._winmm = self._winmm, None
        if winmm is None:
            return
        try:
            code = winmm.timeEndPeriod(PERIOD_MS)
        except (OSError, AttributeError) as exc:
            log.warning("timer.resolution_release_failed", extra={"error": type(exc).__name__})
            return
        if code != TIMERR_NOERROR:
            log.warning("timer.resolution_release_failed", extra={"code": code})
            return
        log.info("timer.resolution_released", extra={"period_ms": PERIOD_MS})
