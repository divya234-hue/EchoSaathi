"""Windows 1 ms timer resolution: asked for at startup, given back exactly once.

The Windows API is never called for real here: `winmm` is a mock.
"""

import asyncio
import contextlib
import sys
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp.test_utils import TestClient, TestServer

from app import main
from app.context import CONTEXT
from app.core import timer
from app.core.timer import PERIOD_MS, TimerResolution
from app.main import make_app

NOCANDO = 97  # TIMERR_NOCANDO


def winmm(begin: Any = 0, end: Any = 0) -> MagicMock:
    lib = MagicMock(spec=["timeBeginPeriod", "timeEndPeriod"])
    for name, value in (("timeBeginPeriod", begin), ("timeEndPeriod", end)):
        if isinstance(value, BaseException):
            getattr(lib, name).side_effect = value
        else:
            getattr(lib, name).return_value = value
    return lib


class TimerResolutionTest(unittest.TestCase):
    def test_windows_asks_once_and_gives_back_once(self) -> None:
        lib = winmm()
        res = TimerResolution("win32", lambda: lib)
        with self.assertLogs("app.core.timer", "INFO") as logs:
            self.assertTrue(res.acquire())
            self.assertTrue(res.acquire())  # already held: not asked again
            res.release()
            res.release()  # already given back: not released again
        lib.timeBeginPeriod.assert_called_once_with(PERIOD_MS)
        lib.timeEndPeriod.assert_called_once_with(PERIOD_MS)
        self.assertFalse(res.held)
        self.assertEqual(
            [r.getMessage() for r in logs.records],
            ["timer.resolution_requested", "timer.resolution_released"],
        )

    def test_other_platforms_never_load_or_call_winmm(self) -> None:
        for platform in ("linux", "darwin", "freebsd14"):
            with self.subTest(platform=platform):
                load = MagicMock()
                res = TimerResolution(platform, load)
                self.assertFalse(res.acquire())
                res.release()
                load.assert_not_called()
                self.assertFalse(res.held)

    def test_winmm_missing_is_logged_and_nothing_is_released(self) -> None:
        load = MagicMock(side_effect=OSError("no winmm"))
        res = TimerResolution("win32", load)
        with self.assertLogs("app.core.timer", "WARNING") as logs:
            self.assertFalse(res.acquire())
        self.assertEqual(logs.records[0].getMessage(), "timer.resolution_unavailable")
        self.assertEqual(logs.records[0].error, "OSError")  # type: ignore[attr-defined]
        res.release()
        self.assertFalse(res.held)

    def test_a_refused_request_is_logged_and_never_released(self) -> None:
        lib = winmm(begin=NOCANDO)
        res = TimerResolution("win32", lambda: lib)
        with self.assertLogs("app.core.timer", "WARNING") as logs:
            self.assertFalse(res.acquire())
        self.assertEqual(logs.records[0].getMessage(), "timer.resolution_refused")
        self.assertEqual(logs.records[0].code, NOCANDO)  # type: ignore[attr-defined]
        res.release()
        lib.timeEndPeriod.assert_not_called()

    def test_a_failing_call_never_raises(self) -> None:
        for begin in (OSError("access denied"), AttributeError("timeBeginPeriod")):
            with self.subTest(begin=type(begin).__name__):
                res = TimerResolution("win32", lambda b=begin: winmm(begin=b))
                with self.assertLogs("app.core.timer", "WARNING"):
                    self.assertFalse(res.acquire())

    def test_a_failing_release_is_logged_never_raises_and_is_not_retried(self) -> None:
        for end, field in ((OSError("gone"), "error"), (NOCANDO, "code")):
            with self.subTest(end=end):
                lib = winmm(end=end)
                res = TimerResolution("win32", lambda lib=lib: lib)
                res.acquire()
                with self.assertLogs("app.core.timer", "WARNING") as logs:
                    res.release()
                record = logs.records[0]
                self.assertEqual(record.getMessage(), "timer.resolution_release_failed")
                self.assertTrue(hasattr(record, field))
                res.release()
                lib.timeEndPeriod.assert_called_once_with(PERIOD_MS)
                self.assertFalse(res.held)

    def test_it_can_be_asked_for_again_after_release(self) -> None:
        lib = winmm()
        res = TimerResolution("win32", lambda: lib)
        res.acquire()
        res.release()
        res.acquire()
        res.release()
        self.assertEqual(lib.timeBeginPeriod.call_count, 2)
        self.assertEqual(lib.timeEndPeriod.call_count, 2)

    def test_the_platform_is_read_when_created(self) -> None:
        load = MagicMock(return_value=winmm())
        with patch.object(timer, "_platform", return_value="linux"):
            self.assertFalse(TimerResolution(load=load).acquire())
        load.assert_not_called()
        with patch.object(timer, "_platform", return_value="win32"):
            self.assertTrue(TimerResolution(load=load).acquire())
        load.assert_called_once_with()

    @unittest.skipIf(sys.platform == "win32", "on Windows winmm really loads")
    def test_the_default_loader_refuses_off_windows(self) -> None:
        with self.assertRaises(OSError):
            timer._winmm()

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_the_default_loader_finds_both_functions_on_windows(self) -> None:
        lib = timer._winmm()  # loads the DLL; neither function is called
        self.assertTrue(callable(lib.timeBeginPeriod))
        self.assertTrue(callable(lib.timeEndPeriod))


def fake_app(**fail: BaseException) -> dict[Any, Any]:
    """The parts of the app `_lifecycle` touches; `fail` names steps that raise."""

    def step(name: str) -> AsyncMock:
        return AsyncMock(side_effect=fail.get(name))

    context = SimpleNamespace(
        metrics=SimpleNamespace(start=step("metrics_start"), stop=step("metrics_stop")),
        cleanup=SimpleNamespace(drain=step("drain"), count=0),
        translation=None,
        accounts=None,
    )
    return {CONTEXT: context}


class LifecycleTest(unittest.TestCase):
    """`main._lifecycle` with the platform, winmm and the sampler replaced, nothing else."""

    def lifecycle(
        self,
        app: dict[Any, Any],
        lib: MagicMock,
        platform: str = "win32",
        sampler_start: BaseException | None = None,
        order: list[str] | None = None,
    ) -> MagicMock:
        """Start and stop `_lifecycle` once; return the winmm loader."""
        load = MagicMock(return_value=lib)
        trace = order if order is not None else []
        sampler = SimpleNamespace(
            start=AsyncMock(side_effect=sampler_start),
            stop=AsyncMock(side_effect=lambda: trace.append("sampler_stop")),
        )

        async def go() -> None:
            async with contextlib.asynccontextmanager(main._lifecycle)(app):  # type: ignore[arg-type]
                trace.append("running")

        with (
            patch.object(timer, "_platform", return_value=platform),
            patch.object(timer, "_winmm", load),
            patch.object(main, "_sampler", return_value=sampler),
        ):
            asyncio.run(go())
        return load

    def traced_winmm(self, order: list[str]) -> MagicMock:
        lib = winmm()
        lib.timeBeginPeriod.side_effect = lambda _ms: order.append("begin") or 0
        lib.timeEndPeriod.side_effect = lambda _ms: order.append("end") or 0
        return lib

    def test_startup_asks_once_and_shutdown_gives_back_once_at_the_very_end(self) -> None:
        order: list[str] = []
        lib = self.traced_winmm(order)
        app = fake_app()
        app[CONTEXT].metrics.stop.side_effect = lambda: order.append("metrics_stop")
        self.lifecycle(app, lib, order=order)
        lib.timeBeginPeriod.assert_called_once_with(PERIOD_MS)
        lib.timeEndPeriod.assert_called_once_with(PERIOD_MS)
        self.assertEqual(order, ["begin", "running", "sampler_stop", "metrics_stop", "end"])

    def test_other_platforms_make_no_windows_call_during_the_lifecycle(self) -> None:
        lib = winmm()
        load = self.lifecycle(fake_app(), lib, platform="linux")
        load.assert_not_called()
        lib.timeBeginPeriod.assert_not_called()
        lib.timeEndPeriod.assert_not_called()

    def test_a_failed_startup_still_gives_it_back_once(self) -> None:
        cases = {
            "metrics start": (fake_app(metrics_start=RuntimeError("db down")), None),
            "sampler start": (fake_app(), RuntimeError("no sampler")),
        }
        for name, (app, sampler_start) in cases.items():
            with self.subTest(name):
                order: list[str] = []
                lib = self.traced_winmm(order)
                with self.assertRaises(RuntimeError):
                    self.lifecycle(app, lib, sampler_start=sampler_start, order=order)
                lib.timeBeginPeriod.assert_called_once_with(PERIOD_MS)
                lib.timeEndPeriod.assert_called_once_with(PERIOD_MS)
                self.assertNotIn("running", order)

    def test_a_failed_shutdown_still_gives_it_back_once(self) -> None:
        for step in ("drain", "metrics_stop"):
            with self.subTest(step):
                lib = winmm()
                with self.assertRaises(RuntimeError):
                    self.lifecycle(fake_app(**{step: RuntimeError("stuck")}), lib)
                lib.timeBeginPeriod.assert_called_once_with(PERIOD_MS)
                lib.timeEndPeriod.assert_called_once_with(PERIOD_MS)

    def test_a_refused_request_does_not_stop_the_server_and_is_not_released(self) -> None:
        lib = winmm(begin=NOCANDO)
        with self.assertLogs("app.core.timer", "WARNING"):
            self.lifecycle(fake_app(), lib)
        lib.timeEndPeriod.assert_not_called()

    def test_a_missing_winmm_does_not_stop_the_server(self) -> None:
        order: list[str] = []
        load = MagicMock(side_effect=OSError("no winmm"))
        with (
            patch.object(timer, "_platform", return_value="win32"),
            patch.object(timer, "_winmm", load),
            patch.object(
                main, "_sampler", return_value=SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
            ),
            self.assertLogs("app.core.timer", "WARNING"),
        ):

            async def go() -> None:
                async with contextlib.asynccontextmanager(main._lifecycle)(fake_app()):  # type: ignore[arg-type]
                    order.append("running")

            asyncio.run(go())
        self.assertEqual(order, ["running"])


class AppTest(unittest.IsolatedAsyncioTestCase):
    """The real app, started and stopped by aiohttp, with winmm mocked."""

    async def test_the_running_app_holds_it_and_gives_it_back_on_shutdown(self) -> None:
        lib = winmm()
        with (
            patch.object(timer, "_platform", return_value="win32"),
            patch.object(timer, "_winmm", MagicMock(return_value=lib)),
        ):
            client = TestClient(TestServer(make_app()))
            await client.start_server()
            try:
                lib.timeBeginPeriod.assert_called_once_with(PERIOD_MS)
                lib.timeEndPeriod.assert_not_called()
            finally:
                await client.close()
        lib.timeBeginPeriod.assert_called_once_with(PERIOD_MS)
        lib.timeEndPeriod.assert_called_once_with(PERIOD_MS)

    async def test_the_running_app_off_windows_makes_no_windows_call(self) -> None:
        load = MagicMock()
        with (
            patch.object(timer, "_platform", return_value="linux"),
            patch.object(timer, "_winmm", load),
        ):
            client = TestClient(TestServer(make_app()))
            await client.start_server()
            await client.close()
        load.assert_not_called()


if __name__ == "__main__":
    unittest.main()
