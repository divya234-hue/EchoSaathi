"""Transcript translation through the WebSocket, with a real database and a fake provider."""

import asyncio
import os
import sqlite3
import tempfile
import threading
import unittest

from alembic import command
from alembic.config import Config

from app.core import telemetry
from app.core.env import BACKEND_DIR
from app.integrations.translation import Translated
from tests.platform.base import AppTest, FakeMic

HI = "कल 10 बजे आइए"
EN = "Come tomorrow at 10"


class FakeTranslator:
    def __init__(self, text: str = EN, block: bool = False) -> None:
        self.text = text
        self.block = block
        self.release = threading.Event()
        self.calls = 0

    def available(self) -> bool:
        return True

    def translate(self, text, source, target, timeout_s):
        self.calls += 1
        if self.block:
            self.release.wait(5)
        return Translated("ok", self.text)


class Page(AppTest):
    async def start(self, user=None):
        user = user or await self.sign_up()
        page = await self.open_page(user)
        await page.send_json({"type": "start_capture"})
        await self.until(page, "capture")
        return user, page

    async def say(self, page, text=HI, lang="hi-IN"):
        await FakeMic.instances[-1].on_text(text, lang, 40, 900)
        return await self.until(page, "transcript")

    async def quiet(self, page, seconds=0.3):
        """Nothing more arrives for a while."""
        with self.assertRaises(TimeoutError):
            message = await page.receive_json(timeout=seconds)
            self.fail(f"unexpected {message}")

    async def save_history(self, user):
        response = await self.client.patch(
            "/api/me", json={"save_history": True}, headers=user["headers"]
        )
        self.assertTrue((await response.json())["save_history"])

    async def saved(self, user):
        response = await self.client.get("/api/conversations", headers=user["headers"])
        items = (await response.json())["items"]
        details = []
        for item in items:
            path = f"/api/conversations/{item['id']}"
            details.append(await (await self.client.get(path, headers=user["headers"])).json())
        return details

    async def finish(self, page):
        await page.send_json({"type": "end_call"})
        await self.until(page, "summary")
        await page.close()
        await self.eventually(lambda: not self.context.pages.has_pages())
        await self.eventually(lambda: not self.context.cleanup._tasks)


class OffByDefaultTest(Page):
    """A server that has not switched translation on, and a page that never asks."""

    async def test_old_pages_see_only_optional_additions(self):
        _, page = await self.start()
        self.assertEqual(
            page.hello["translation"],
            {"available": False, "enabled": False, "target": None, "languages": []},
        )
        transcript = await self.say(page)
        self.assertEqual(
            set(transcript), {"type", "id", "text", "lang", "latency_ms"}
        )  # the old fields are all still there, unchanged
        self.assertEqual((transcript["text"], transcript["lang"]), (HI, "hi-IN"))
        await self.quiet(page)  # no translation nobody asked for

    async def test_asking_on_a_server_without_it_is_refused_safely(self):
        _, page = await self.start()
        await page.send_json({"type": "set_translation", "enabled": True, "target": "en"})
        error = await self.until(page, "error")
        self.assertEqual(error["code"], "translation_unavailable")
        state = await self.until(page, "translation_state")
        self.assertEqual(state, {"type": "translation_state", "enabled": False, "target": None})
        await self.say(page)
        await self.quiet(page)


class TranslationTest(Page):
    overrides = {"translation_enabled": True}

    def setUp(self) -> None:
        super().setUp()
        self.fake = FakeTranslator()

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        assert self.context.translation is not None
        self.context.translation.translator = self.fake

    async def translating(self, target="en", user=None):
        user, page = await self.start(user)
        self.assertTrue(page.hello["translation"]["available"])
        self.assertEqual(page.hello["translation"]["languages"], ["en", "hi"])
        await page.send_json({"type": "set_translation", "enabled": True, "target": target})
        state = await self.until(page, "translation_state")
        self.assertEqual((state["enabled"], state["target"]), (True, target.split("-")[0]))
        return user, page

    async def test_hindi_to_english_beside_the_original(self):
        _, page = await self.translating("en-IN")
        transcript = await self.say(page)
        result = await self.until(page, "translation")
        self.assertEqual(
            result,
            {
                "type": "translation",
                "line_id": transcript["id"],
                "status": "ok",
                "text": EN,
                "source_lang": "hi",
                "target_lang": "en",
                "cached": False,
                "reason": None,
            },
        )
        self.assertEqual(transcript["text"], HI)  # never replaced

    async def test_english_to_hindi(self):
        self.fake.text = HI
        _, page = await self.translating("hi")
        transcript = await self.say(page, EN, "en-IN")
        result = await self.until(page, "translation")
        self.assertEqual((result["line_id"], result["text"]), (transcript["id"], HI))

    async def test_same_language_is_skipped_without_a_request(self):
        _, page = await self.translating("en")
        await self.say(page, EN, "en-IN")
        result = await self.until(page, "translation")
        self.assertEqual(
            (result["status"], result["reason"], result["text"]), ("skipped", "same_language", None)
        )
        self.assertEqual(self.fake.calls, 0)

    async def test_an_unknown_caller_language_is_skipped(self):
        _, page = await self.translating("en")
        await self.say(page, "কাল আসুন", "bn-IN")
        self.assertEqual((await self.until(page, "translation"))["reason"], "unsupported")
        await self.say(page, HI, None)
        self.assertEqual((await self.until(page, "translation"))["reason"], "unsupported")
        self.assertEqual(self.fake.calls, 0)

    async def test_an_unsupported_target_is_refused_server_side(self):
        _, page = await self.start()
        for target in ("bn", "mr", None, "../../etc"):
            await page.send_json({"type": "set_translation", "enabled": True, "target": target})
            self.assertEqual((await self.until(page, "error"))["code"], "unsupported_language")
            state = await self.until(page, "translation_state")
            self.assertFalse(state["enabled"])
        await self.say(page)
        await self.quiet(page)

    async def test_turning_it_off_stops_translations(self):
        _, page = await self.translating()
        await page.send_json({"type": "set_translation", "enabled": False})
        self.assertFalse((await self.until(page, "translation_state"))["enabled"])
        await self.say(page)
        await self.quiet(page)

    async def test_a_repeated_line_comes_from_this_pages_cache(self):
        _, page = await self.translating()
        await self.say(page)
        self.assertFalse((await self.until(page, "translation"))["cached"])
        await self.say(page)
        self.assertTrue((await self.until(page, "translation"))["cached"])
        self.assertEqual(self.fake.calls, 1)

    async def test_one_page_has_a_limited_number_in_flight(self):
        self.fake.block = True
        self.addCleanup(self.fake.release.set)
        _, page = await self.translating()
        limit = self.settings.translation_per_call
        for i in range(limit):
            await self.say(page, f"{HI} {i}")
        await self.say(page, f"{HI} again")
        busy = await self.until(page, "translation")
        self.assertEqual((busy["status"], busy["reason"]), ("skipped", "busy"))
        self.assertEqual(self.fake.calls, limit)

    async def test_a_reply_is_spoken_while_a_translation_waits(self):
        self.fake.block = True
        self.addCleanup(self.fake.release.set)
        _, page = await self.translating()
        await self.say(page)
        await page.send_json({"type": "reply", "text": "Yes"})
        self.assertEqual((await self.until(page, "speak"))["text"], "Yes")
        self.fake.release.set()
        self.assertEqual((await self.until(page, "translation"))["status"], "ok")

    async def test_line_ids_never_repeat_across_new_calls(self):
        _, page = await self.translating()
        first = await self.say(page)
        await self.until(page, "translation")
        await page.send_json({"type": "new_call"})
        await self.until(page, "capture")
        await page.send_json({"type": "start_capture"})
        await self.until(page, "capture")
        second = await self.say(page)
        self.assertGreater(second["id"], first["id"])
        result = await self.until(page, "translation")
        self.assertEqual(result["line_id"], second["id"])
        # The cache was emptied with the old conversation.
        self.assertEqual(self.fake.calls, 2)

    async def test_set_translation_is_counted_by_name(self):
        _, page = await self.translating()
        counts = {
            m.a: m.cell.count for m in telemetry.STORE.measurements() if m.name == "ws_messages"
        }
        self.assertGreaterEqual(counts.get("set_translation", 0), 1)

    # --- history -----------------------------------------------------------

    async def test_history_off_keeps_neither_text(self):
        user, page = await self.translating()
        await self.say(page)
        await self.until(page, "translation")
        await self.finish(page)
        self.assertEqual(await self.saved(user), [])

    async def test_history_on_keeps_both_with_their_languages(self):
        user = await self.sign_up()
        await self.save_history(user)
        _, page = await self.translating(user=user)
        await self.say(page)
        await self.until(page, "translation")
        await self.say(page, EN, "en-IN")  # same language: no translation kept
        await self.until(page, "translation")
        await self.finish(page)
        [conversation] = await self.saved(user)
        first, second = conversation["messages"]
        self.assertEqual(
            first,
            {
                "speaker": "caller",
                "text": HI,
                "lang": "hi-IN",
                "translation": EN,
                "translation_lang": "en",
            },
        )
        self.assertEqual((second["translation"], second["translation_lang"]), (None, None))

    async def test_a_translation_still_pending_at_the_end_is_dropped(self):
        self.fake.block = True
        user = await self.sign_up()
        await self.save_history(user)
        _, page = await self.translating(user=user)
        await self.say(page)
        await page.send_json({"type": "end_call"})
        await self.until(page, "summary")
        self.fake.release.set()
        await self.quiet(page, 0.5)  # never sent
        await page.close()
        await self.eventually(lambda: not self.context.pages.has_pages())
        await self.eventually(lambda: not self.context.cleanup._tasks)
        [conversation] = await self.saved(user)
        self.assertEqual(conversation["messages"][0]["text"], HI)
        self.assertIsNone(conversation["messages"][0]["translation"])

    async def test_closing_the_page_cancels_pending_work(self):
        self.fake.block = True
        self.addCleanup(self.fake.release.set)
        _, page = await self.translating()
        await self.say(page)
        await page.close()
        await self.eventually(lambda: not self.context.pages.has_pages())
        await self.eventually(lambda: not self.context.cleanup._tasks)
        self.fake.release.set()
        service = self.context.translation
        assert service is not None
        await self.eventually(lambda: service.busy == 0)


class ProviderDownTest(Page):
    overrides = {"translation_enabled": True, "translation_timeout_s": 0.2}

    async def test_a_failing_provider_never_ends_the_call(self):
        class Down(FakeTranslator):
            def translate(self, *args):
                raise ConnectionError("unreachable")

        assert self.context.translation is not None
        self.context.translation.translator = Down()
        _, page = await self.start()
        await page.send_json({"type": "set_translation", "enabled": True, "target": "en"})
        await self.until(page, "translation_state")
        await self.say(page)
        result = await self.until(page, "translation")
        self.assertEqual((result["status"], result["reason"]), ("failed", "provider"))
        # The call goes on: the next line is transcribed and a reply is spoken.
        await self.say(page, "फिर से")
        await page.send_json({"type": "reply", "text": "Okay"})
        self.assertEqual((await self.until(page, "speak"))["text"], "Okay")

    async def test_a_slow_provider_times_out(self):
        slow = FakeTranslator(block=True)
        self.addCleanup(slow.release.set)
        assert self.context.translation is not None
        self.context.translation.translator = slow
        _, page = await self.start()
        await page.send_json({"type": "set_translation", "enabled": True, "target": "en"})
        await self.until(page, "translation_state")
        await self.say(page)
        result = await self.until(page, "translation")
        self.assertEqual((result["status"], result["reason"]), ("failed", "timeout"))

    async def test_no_key_means_unavailable(self):
        class NoKey(FakeTranslator):
            def available(self) -> bool:
                return False

        assert self.context.translation is not None
        self.context.translation.translator = NoKey()
        _, page = await self.start()
        self.assertFalse(page.hello["translation"]["available"])
        await asyncio.sleep(0)


class MigrationTest(unittest.TestCase):
    """0003 adds two empty columns and keeps every line already saved; it can be undone."""

    def test_up_and_down_keep_existing_lines(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            path = os.path.join(folder, "m.db").replace("\\", "/")
            config = Config(str(BACKEND_DIR / "alembic.ini"))
            config.attributes["database_url"] = f"sqlite+aiosqlite:///{path}"

            def columns() -> set[str]:
                with sqlite3.connect(path) as db:
                    return {row[1] for row in db.execute("PRAGMA table_info(messages)")}

            command.upgrade(config, "0002")
            self.assertNotIn("translation", columns())
            with sqlite3.connect(path) as db:  # foreign keys are off in a bare connection
                db.execute(
                    "INSERT INTO messages (id, conversation_id, position, speaker, text, lang) "
                    "VALUES ('m1', 'c1', 0, 'caller', ?, 'hi-IN')",
                    (HI,),
                )
            command.upgrade(config, "0003")
            self.assertLessEqual({"translation", "translation_lang"}, columns())
            with sqlite3.connect(path) as db:
                row = db.execute(
                    "SELECT text, lang, translation, translation_lang FROM messages"
                ).fetchone()
            self.assertEqual(row, (HI, "hi-IN", None, None))
            command.downgrade(config, "0002")
            self.assertFalse({"translation", "translation_lang"} & columns())
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("SELECT text FROM messages").fetchone(), (HI,))
