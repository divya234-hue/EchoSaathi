"""The load-test harness: scenarios, the child environment, the report and the stand-ins."""

import copy
import json
import unittest

from aiohttp.test_utils import TestClient, TestServer

from loadtest import config, report
from loadtest.generator import Page, Stats
from loadtest.serve import MockTranslator
from loadtest.standins import StandIns, marker, marker_id


class ScenarioTest(unittest.TestCase):
    def test_every_shipped_scenario_is_valid(self) -> None:
        names = json.loads(config.SCENARIOS.read_text("utf-8"))["scenarios"]
        self.assertGreaterEqual(len(names), 10)
        for name in names:
            with self.subTest(name):
                resolved = config.load(name)
                self.assertTrue(resolved["sessions"])

    def test_defaults_fill_in_what_a_scenario_leaves_out(self) -> None:
        resolved = config.resolve({"stt": {"latency_ms": 500}})
        self.assertEqual(resolved["stt"]["latency_ms"], 500)
        self.assertEqual(resolved["stt"]["language"], "en")
        self.assertIsNone(resolved["translation"])  # translation stays off by default
        self.assertEqual(resolved["database"], "sqlite")

    def test_resolving_does_not_change_the_defaults(self) -> None:
        before = copy.deepcopy(config.DEFAULTS)
        config.resolve({"events": {"storm": {"at_s": 5, "jitter_s": 1}}})
        self.assertEqual(config.DEFAULTS, before)

    def test_rejects_bad_settings(self) -> None:
        bad = {
            "unknown key": {"sesions": [10]},
            "rate above 1": {"llm": {"latency_ms": 1, "failure_rate": 1.5}},
            "negative latency": {"tts": {"latency_ms": -1}},
            "unknown section key": {"stt": {"speed": 2}},
            "event after the run": {"duration_s": 10, "events": {"provider_drop_at_s": 12}},
            "storm after the run": {"duration_s": 10, "events": {"storm": {"at_s": 11}}},
            "database event on sqlite": {"events": {"db_outage": {"at_s": 1, "seconds": 2}}},
            "empty sessions": {"sessions": []},
            "zero sessions": {"sessions": [0]},
            "no generators": {"generators": 0},
            "zero bucket": {"bucket_s": 0},
            "unknown profile option": {"profile": {"flame": True}},
            "bad language": {"stt": {"language": "fr"}},
            "bad database": {"database": "mysql"},
        }
        for name, override in bad.items():
            with self.subTest(name), self.assertRaises(config.ScenarioError):
                config.resolve(override)

    def test_unknown_scenario(self) -> None:
        with self.assertRaises(config.ScenarioError):
            config.load("no-such-scenario")


class ChildEnvTest(unittest.TestCase):
    def test_strips_credentials_and_provider_settings(self) -> None:
        parent = {
            "PATH": "/bin",
            "GNANI_API_KEY": "real",
            "LLM_API_KEY": "real",
            "LLM_BASE_URL": "https://provider.example",
            "EXOTEL_TOKEN": "real",
            "OPENAI_API_KEY": "real",
            "DATABASE_URL": "postgresql://u:p@db/prod",
            "TEST_DATABASE_URL": "postgresql://u:p@db/test",
            "LOADTEST_DATABASE_URL": "postgresql://u:p@db/load",
            "JWT_SECRET": "real",
            "MY_PASSWORD": "real",
            "github_token": "real",
            "TRANSLATION_ENABLED": "1",
        }
        env = config.child_env({"JWT_SECRET": "throwaway"}, base=parent)
        self.assertEqual(env["PATH"], "/bin")
        self.assertEqual(env["JWT_SECRET"], "throwaway")  # only what the harness sets
        for key in parent:
            if key not in ("PATH", "JWT_SECRET"):
                self.assertNotIn(key, env)
        self.assertEqual(env["PYTHONIOENCODING"], "utf-8")


def latency_block(value: float | None = 10.0) -> dict:
    if value is None:
        return {"count": 0, "p50": None, "p95": None, "p99": None, "max": None}
    return {"count": 3, "p50": value, "p95": value, "p99": value, "max": value}


def a_run(sessions: int = 10, repeat: int = 1, p95: float = 40.0) -> dict:
    span = {"start": 1.0, "peak": 2.0, "end": 1.0}
    return {
        "repeat": repeat,
        "sessions": sessions,
        "duration_s": 20.0,
        "started_at": "2026-12-21T00:00:00+00:00",
        "latency_ms": {name: latency_block(p95) for name in report.LATENCIES},
        "audio_pace_pct": 99.9,
        "generator_pace_pct": 100.0,
        "generator_cpu_pct": 12.0,
        "errors": {},
        "provider": {},
        "server": {
            "samples": 20,
            "rss_bytes": {"start": 1e8, "peak": 2e8, "end": 1.5e8},
            "threads": span,
            "asyncio_tasks": span,
            "loop_lag_ms": {"p99_peak": 5.0, "max_peak": 9.0},
            "pools": {
                "provider_active_peak": 3,
                "provider_waiting_peak": 0,
                "translation_active_peak": None,
            },
            "cleanup_tasks": span,
        },
        "leftovers": {key: 0 for key in report.LEFTOVER_KEYS},
        "history": {"enabled": False},
        "events": {},
        "markers": {"sent": 10, "answered": 10, "lost": 0},
        "timeseries": {"bucket_s": 5.0, "buckets": []},
    }


def a_report(runs: list[dict]) -> dict:
    return {
        "schema_version": report.SCHEMA_VERSION,
        "kind": "synthetic",
        "scenario": "baseline",
        "config": config.resolve({}),
        "environment": {"platform": "x", "python": "3", "cpu_count": 8, "database": {}},
        "runs": runs,
        "summary": report.summarize(runs),
        "generated_at": "2026-12-21T00:00:00+00:00",
    }


class ReportTest(unittest.TestCase):
    def test_a_complete_report_is_valid(self) -> None:
        doc = a_report([a_run(), a_run(repeat=2)])
        self.assertEqual(report.validate(doc), [])
        json.dumps(doc)  # serialisable

    def test_finds_missing_and_mistyped_fields(self) -> None:
        run = a_run()
        del run["leftovers"]["pages"]
        run["latency_ms"]["transcript"] = {"p50": 1}
        run["errors"] = []
        del run["server"]["threads"]
        doc = a_report([a_run()])
        doc["runs"] = [run]
        doc["kind"] = "production"
        del doc["environment"]["python"]
        problems = report.validate(doc)
        joined = "\n".join(problems)
        for expected in (
            "leftovers.pages missing",
            "latency_ms.transcript malformed",
            "errors has the wrong type",
            "server.threads missing",
            "kind must be 'synthetic'",
            "environment.python missing",
        ):
            self.assertIn(expected, joined)

    def test_an_empty_document_is_invalid(self) -> None:
        self.assertTrue(report.validate({}))

    def test_summary_takes_the_median_of_repeats(self) -> None:
        runs = [a_run(p95=p) for p in (30.0, 50.0, 40.0)] + [a_run(sessions=25)]
        summary = report.summarize(runs)
        self.assertEqual(summary["10"]["repeats"], 3)
        self.assertEqual(
            summary["10"]["transcript_p95_ms"], {"median": 40.0, "min": 30.0, "max": 50.0}
        )
        self.assertEqual(summary["25"]["repeats"], 1)
        self.assertTrue(summary["10"]["leftovers_clean"])

    def test_a_missing_figure_is_none_in_the_summary(self) -> None:
        run = a_run()
        run["latency_ms"]["recovery"] = latency_block(None)
        self.assertIsNone(report.summarize([run])["10"]["recovery_p95_ms"])

    def test_leftovers(self) -> None:
        clean = {key: 0 for key in report.LEFTOVER_KEYS}
        self.assertTrue(report.clean(clean))
        self.assertTrue(report.clean(clean | {"asyncio_tasks_added": -2}))
        self.assertFalse(report.clean(clean | {"pages": 1}))
        self.assertFalse(report.clean(clean | {"asyncio_tasks_added": 3}))
        self.assertFalse(report.clean(clean | {"cleanup_tasks": None}))  # unknown is not clean

    def test_latency_summary(self) -> None:
        self.assertEqual(report.latency([])["count"], 0)
        stats = report.latency([i / 1000 for i in range(1, 101)])
        self.assertEqual((stats["p50"], stats["p95"], stats["p99"]), (50.0, 95.0, 99.0))
        self.assertEqual(stats["max"], 100.0)

    def test_reads_runtime_figures_from_metrics_text(self) -> None:
        text = "\n".join(
            (
                "# TYPE runtime_rss_bytes gauge",
                "runtime_rss_bytes 1.5e+08",
                "# TYPE runtime_threads gauge",
                "runtime_threads 12",
                "# TYPE runtime_event_loop_lag_window_seconds gauge",
                'runtime_event_loop_lag_window_seconds{stat="p99"} 0.004',
                "# TYPE runtime_pool_workers gauge",
                'runtime_pool_workers{pool="provider"} 64',
                "# TYPE runtime_pool_tasks gauge",
                'runtime_pool_tasks{pool="provider",state="active"} 3',
                'runtime_pool_tasks{pool="provider",state="waiting"} 9',
                "# TYPE ws_connections gauge",
                'ws_connections{kind="page"} 7',
                "",
            )
        )
        snap = report.server_snapshot(report.parse_metrics(text))
        self.assertEqual(snap["rss_bytes"], 1.5e8)
        self.assertEqual(snap["threads"], 12)
        self.assertEqual(snap["loop_lag_ms"]["p99"], 4.0)
        self.assertIsNone(snap["loop_lag_ms"]["max"])
        self.assertEqual(snap["pools"], {"provider": {"active": 3, "waiting": 9}})
        self.assertEqual(snap["pages"], 7)
        self.assertIsNone(snap["cleanup_tasks"])  # not exported: unknown, not zero

    def test_peaks_over_a_run(self) -> None:
        snaps = [
            {
                "rss_bytes": rss,
                "threads": 10,
                "asyncio_tasks": 5,
                "loop_lag_ms": {"p99": lag, "max": lag},
                "pools": {"provider": {"active": 1, "waiting": waiting}},
                "cleanup_tasks": 0,
            }
            for rss, lag, waiting in ((1.0, 2.0, 0), (3.0, 9.0, 4), (2.0, 1.0, 0))
        ]
        peaks = report.peaks(snaps)
        self.assertEqual(peaks["rss_bytes"], {"start": 1.0, "peak": 3.0, "end": 2.0})
        self.assertEqual(peaks["loop_lag_ms"]["p99_peak"], 9.0)
        self.assertEqual(peaks["pools"]["provider_waiting_peak"], 4)
        self.assertEqual(report.peaks([])["samples"], 0)


class StandInsTest(unittest.IsolatedAsyncioTestCase):
    async def client(self, settings: dict) -> TestClient:
        client = TestClient(TestServer(StandIns(settings).app()))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def test_speech_recognition_answers_a_marker(self) -> None:
        client = await self.client({"stt": {"language": "hi"}})
        ws = await client.ws_connect("/stt")
        self.assertEqual((await ws.receive_json())["type"], "connected")
        await ws.send_bytes(bytes(1024))
        await ws.send_bytes(marker(41))
        event = await ws.receive_json(timeout=5)
        self.assertEqual(event["type"], "transcript")
        self.assertEqual(event["detected_language_code"], "hi-IN")
        self.assertTrue(event["text"].endswith(" 41"))  # the marker's own number
        await ws.send_bytes(marker(42))
        self.assertNotEqual((await ws.receive_json(timeout=5))["text"], event["text"])
        stats = await (await client.get("/control/stats")).json()
        self.assertEqual(stats["frames"], 3)
        self.assertEqual(stats["open_stt"], 1)
        dropped = await (await client.post("/control/drop")).json()
        self.assertEqual(dropped["dropped"], 1)
        await ws.close()

    async def test_refuses_speech_connections_at_the_failure_rate(self) -> None:
        client = await self.client({"stt": {"failure_rate": 1.0}})
        response = await client.get("/stt")
        self.assertEqual(response.status, 503)

    async def test_synthesis_streams_audio_then_a_final_event(self) -> None:
        client = await self.client({"tts": {"latency_ms": 0}})
        body = await (await client.post("/api/v1/tts/sse", json={})).text()
        self.assertEqual(body.count('"audio"'), 10)
        self.assertIn('"is_final": true', body)

    async def test_language_model_answers_suggestions_and_summaries(self) -> None:
        client = await self.client({"llm": {"latency_ms": 0}})
        suggest = {"messages": [{"role": "system", "content": "suggest ONE reply"}]}
        answer = await (await client.post("/v1/chat/completions", json=suggest)).json()
        self.assertEqual(json.loads(answer["choices"][0]["message"]["content"]), ["ठीक है"])
        other = {"messages": [{"role": "system", "content": "summarise"}]}
        answer = await (await client.post("/v1/chat/completions", json=other)).json()
        self.assertIn("summary", json.loads(answer["choices"][0]["message"]["content"]))

    async def test_language_model_fails_at_the_failure_rate(self) -> None:
        client = await self.client({"llm": {"latency_ms": 0, "failure_rate": 1.0}})
        response = await client.post("/v1/chat/completions", json={"messages": []})
        self.assertEqual(response.status, 500)


class MarkerTest(unittest.TestCase):
    def test_a_marker_carries_its_number(self) -> None:
        frame = marker(123_456)
        self.assertEqual(len(frame), 1024)  # a whole audio frame
        self.assertEqual(marker_id(frame), 123_456)
        self.assertIsNone(marker_id(bytes(1024)))
        self.assertIsNone(marker_id(frame[:512]))


class TranscriptMatchingTest(unittest.TestCase):
    """A late transcript belongs to the marker it names, not to the newest one."""

    def page(self) -> Page:
        stats = Stats(t0=1000.0)
        plan = {"tokens": ["t0", "t1"], "server": "http://x"}
        return Page(1, plan, stats, http=None)  # type: ignore[arg-type]

    def test_matches_by_number_however_late(self) -> None:
        page = self.page()
        first, second = page.next_marker, page.next_marker + 1
        page.markers[first] = (1001.0, 50.0)
        page.markers[second] = (1004.0, 53.0)
        # The first marker's transcript arrives after the second marker was sent.
        page._transcript({"text": f"hello there {first}"}, now=55.5)
        self.assertEqual(page.stats.events["transcript"], [[1.0, 5.5]])
        self.assertIn(second, page.markers)  # still waiting: not consumed by the first

    def test_duplicate_and_foreign_transcripts_are_counted_not_matched(self) -> None:
        page = self.page()
        number = page.next_marker
        page.markers[number] = (1001.0, 50.0)
        page._transcript({"text": f"x {number}"}, now=51.0)
        page._transcript({"text": f"x {number}"}, now=52.0)  # the same line again
        page._transcript({"text": "x 7"}, now=52.0)  # another page's number
        page._transcript({"text": "no number"}, now=52.0)
        self.assertEqual(len(page.stats.events["transcript"]), 1)
        self.assertEqual(page.stats.duplicate_transcripts, 1)
        self.assertEqual(page.stats.unmatched_transcripts, 2)


class TimeSeriesTest(unittest.TestCase):
    def snap(self, t: float, frames: float, received: float, dropped: float, rss: float) -> dict:
        return {
            "t": t,
            "standin_frames": frames,
            "standin_lag_ms": 1.0,
            "audio": {"received": received, "dropped": dropped, "sent": received - dropped,
                      "gap": 0.0, "muted": 0.0},
            "audio_pump_resets": 0.0,
            "audio_skipped_ticks": 0.0,
            "audio_send_s": 0.0,
            "audio_queue": 3.0,
            "audio_queue_max": 2.0,
            "lag_ticks": {"total": t * 4, "over_50ms": t, "over_100ms": 0.0, "over_250ms": 0.0},
            "loop_lag_ms": {"p99": 5.0, "max": 9.0},
            "rss_bytes": rss,
            "threads": 10,
            "asyncio_tasks": 20,
            "pools": {"provider": {"active": 1, "waiting": 0}},
            "cleanup_tasks": 0,
        }  # fmt: skip

    def test_buckets_use_changes_in_counters(self) -> None:
        # Two sessions; the stand-in gets half the frames it should in the second bucket.
        per_s = 2 / 0.032
        series = [
            self.snap(-1.0, 0.0, 0.0, 0.0, 1e8),
            self.snap(9.0, 10 * per_s, 625.0, 0.0, 1e8),
            self.snap(19.0, 10 * per_s + 5 * per_s, 1250.0, 100.0, 2e8),
        ]
        events = {"transcript": [[1.0, 0.05], [12.0, 3.0]], "first_audio": [], "suggestion": []}
        ts = report.timeseries(series, events, [1.0, 12.0, 15.0], [15.0], [[1.0, 0.002]],
                               sessions=2, run_s=20.0, bucket_s=10.0)  # fmt: skip
        first, second = ts["buckets"]
        self.assertEqual(first["pace_pct"], 100.0)
        self.assertEqual(second["pace_pct"], 50.0)
        self.assertEqual(second["audio_frames"]["dropped"], 100.0)
        self.assertEqual(first["transcript_ms"]["p50"], 50.0)
        self.assertEqual(second["transcript_ms"]["p50"], 3000.0)  # by marker send time
        self.assertEqual((second["markers_sent"], second["markers_lost"]), (2, 1))
        self.assertEqual(second["markers_lost_pct"], 50.0)
        self.assertEqual(second["loop_lag"]["over_50ms_pct"], 25.0)
        self.assertEqual(second["rss_mb_peak"], round(2e8 / 2**20, 1))
        self.assertEqual(first["generator_lag_ms"]["max"], 2.0)

    def test_a_bucket_with_no_samples_is_empty_not_wrong(self) -> None:
        ts = report.timeseries([], {}, [], [], [], sessions=1, run_s=12.0, bucket_s=5.0)
        self.assertEqual(len(ts["buckets"]), 3)
        self.assertIsNone(ts["buckets"][0]["pace_pct"])
        self.assertIsNone(ts["buckets"][0]["markers_lost_pct"])

    def test_bucket_width(self) -> None:
        self.assertEqual(report.auto_bucket(20.5), 5.0)
        self.assertEqual(report.auto_bucket(600.5), 30.0)
        self.assertEqual(report.auto_bucket(3600.5), 60.0)

    def test_profile_summary(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "stacks.collapsed").write_text("a;b;c 6\na;b 2\na;d 2\n", "utf-8")
            profile = {
                "samples": 20, "busy_share": 0.5, "timeline": [],
                "marks": [{"label": "warm", "objects": {"dict": 10, "Call": 2}},
                          {"label": "after", "objects": {"dict": 15, "Call": 2}}],
            }  # fmt: skip
            summary = report.profile_summary(profile, path)
        self.assertEqual(summary["top_own"][0], ["c", 60.0])
        self.assertEqual(dict(summary["top_inclusive"])["a"], 100.0)
        self.assertEqual(summary["object_growth"][0], ("dict", 5))


class MockTranslatorTest(unittest.TestCase):
    def test_answers_or_fails_as_configured(self) -> None:
        self.assertEqual(MockTranslator(0, 0.0).translate("x", "hi", "en", 1).status, "ok")
        self.assertEqual(MockTranslator(0, 1.0).translate("x", "hi", "en", 1).status, "failed")
        self.assertTrue(MockTranslator(0, 0.0).available())


if __name__ == "__main__":
    unittest.main()
