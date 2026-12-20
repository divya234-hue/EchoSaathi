"""Phone call records follow the same setting and the same owner as conversations."""

import logging
import threading
import uuid
from datetime import UTC, datetime
from unittest.mock import patch

from sqlalchemy import func, select

import exotel
from app.db.models import PhoneCall
from tests.platform.base import PASSWORD, FakeMic
from tests.platform.test_carrier import ASHA_LINE, BEN_LINE, PhoneTest


class CallPrivacyTest(PhoneTest):
    async def rows(self):
        """Every record in the database, whoever it belongs to."""
        async with self.context.require_accounts().database.session() as db:
            return await db.scalar(select(func.count()).select_from(PhoneCall))

    async def live_call(self, user, number, sid="s1"):
        page = await self.open_page(user)
        line = await self.ring(number, sid=sid)
        await self.until(page, "carrier")
        return page, line

    async def hang_up(self, line):
        """The caller hangs up. Returns once every save step has finished."""
        await line.send_json({"event": "stop"})
        await self.closed_with(line)
        await self.settled()

    # --- inbound -------------------------------------------------------------

    async def test_nothing_is_recorded_by_default(self):
        _, line = await self.live_call(self.asha, ASHA_LINE)
        await self.hang_up(line)
        self.assertEqual(await self.rows(), 0)

    async def test_a_call_is_recorded_when_history_is_on(self):
        await self.set_history(self.asha, True)
        _, line = await self.live_call(self.asha, ASHA_LINE)
        await self.hang_up(line)
        self.assertEqual(len(await self.records(self.asha)), 1)

    async def test_nothing_is_recorded_however_the_call_ends(self):
        page, _ = await self.live_call(self.asha, ASHA_LINE, "a")
        await page.send_json({"type": "end_call"})
        await self.until(page, "summary")
        await page.close()
        await self.settled()

        page, _ = await self.live_call(self.asha, ASHA_LINE, "b")
        await page.close()
        await self.settled()

        _, line = await self.live_call(self.asha, ASHA_LINE, "c")
        await line.close()
        await self.settled()
        self.assertEqual(await self.rows(), 0)

    # --- changes during a call -------------------------------------------------

    async def test_turning_history_off_during_a_call_prevents_the_record(self):
        await self.set_history(self.asha, True)
        page, line = await self.live_call(self.asha, ASHA_LINE)
        await FakeMic.instances[-1].on_text("hello", "en-IN", 40, 900)
        await self.until(page, "transcript")
        await self.set_history(self.asha, False)
        await self.hang_up(line)
        await page.send_json({"type": "end_call"})
        await self.until(page, "summary")
        await page.close()
        await self.eventually(lambda: not self.context.pages.has_pages())
        self.assertEqual(await self.rows(), 0)
        response = await self.client.get("/api/conversations", headers=self.asha["headers"])
        self.assertEqual((await response.json())["total"], 0)

    async def test_turning_history_on_during_a_call_keeps_it(self):
        """The setting counts when the call ends, as it does for conversations."""
        _, line = await self.live_call(self.asha, ASHA_LINE)
        await self.set_history(self.asha, True)
        await self.hang_up(line)
        self.assertEqual(len(await self.records(self.asha)), 1)

    async def test_a_slow_hangup_cannot_record_after_history_is_turned_off(self):
        await self.set_history(self.asha, True)
        asked, answer = threading.Event(), threading.Event()
        self.addCleanup(answer.set)

        def slow_hangup(*_):
            asked.set()
            answer.wait(5)
            return 200

        with (
            patch.object(exotel, "hangup_request", return_value=("https://example.invalid", {})),
            patch.object(exotel, "_post_hangup", slow_hangup),
        ):
            page, _ = await self.live_call(self.asha, ASHA_LINE)
            await page.send_json({"type": "end_call"})
            await self.eventually(asked.is_set)
            await page.close()  # the rest now happens in the background
            await self.set_history(self.asha, False)
            answer.set()
            await self.settled()
            await self.eventually(lambda: not self.context.pages.has_pages())
        self.assertEqual(await self.rows(), 0)

    # --- earlier records, owners and deletion ------------------------------------

    async def test_earlier_records_stay_when_history_is_turned_off(self):
        await self.set_history(self.asha, True)
        _, line = await self.live_call(self.asha, ASHA_LINE, "a")
        await self.hang_up(line)
        before = await self.records(self.asha)
        await self.set_history(self.asha, False)
        line = await self.ring(ASHA_LINE, sid="b")
        await self.eventually(lambda: self.context.pages._phone_calls == 1)
        await self.hang_up(line)
        self.assertEqual(len(before), 1)
        self.assertEqual(await self.records(self.asha), before)

    async def test_each_call_follows_its_own_owners_setting(self):
        await self.set_history(self.asha, True)
        _, hers = await self.live_call(self.asha, ASHA_LINE, "a")
        _, his = await self.live_call(self.ben, BEN_LINE, "b")
        await hers.send_json({"event": "stop"})
        await self.hang_up(his)
        self.assertEqual(len(await self.records(self.asha)), 1)
        self.assertEqual(await self.records(self.ben), [])
        self.assertEqual(await self.records(self.admin), [])
        self.assertEqual(await self.rows(), 1)
        self.assertEqual((await self.client.get("/api/phone-calls")).status, 401)

    async def test_deleting_an_account_removes_its_records_and_adds_none(self):
        for user, number in ((self.asha, ASHA_LINE), (self.ben, BEN_LINE)):
            await self.set_history(user, True)
            _, line = await self.live_call(user, number)
            await self.hang_up(line)
        self.assertEqual(await self.rows(), 2)
        await self.live_call(self.asha, ASHA_LINE, "late")
        with self.assertNoLogs("app.exotel", logging.ERROR):
            response = await self.client.delete(
                "/api/me", json={"password": PASSWORD}, headers=self.asha["headers"]
            )
            self.assertEqual(response.status, 204)
            await self.settled()
        self.assertEqual(await self.rows(), 1)
        self.assertEqual(len(await self.records(self.ben)), 1)

    # --- any direction -----------------------------------------------------------

    async def test_the_save_step_itself_applies_the_setting(self):
        """There are no outbound calls yet. One added later saves through this too."""
        history = self.context.require_accounts().history

        def call(user_id):
            now = datetime.now(UTC)
            return PhoneCall(
                user_id=user_id, caller_masked="••••1234", started_at=now, ended_at=now,
                end_reason="user_ended",
            )  # fmt: skip

        owner = uuid.UUID(self.asha["id"])
        self.assertFalse(await history.record_phone_call(call(owner)))
        self.assertFalse(await history.record_phone_call(call(uuid.uuid4())))
        self.assertEqual(await self.rows(), 0)
        await self.set_history(self.asha, True)
        self.assertTrue(await history.record_phone_call(call(owner)))
        self.assertEqual(await self.rows(), 1)

    async def test_the_log_does_not_hold_the_callers_digits(self):
        with self.assertLogs("app.exotel", logging.INFO) as logs:
            _, line = await self.live_call(self.asha, ASHA_LINE)
            await self.hang_up(line)
        self.assertTrue(logs.records)
        for record in logs.records:
            self.assertNotIn("5678", str(vars(record)))
