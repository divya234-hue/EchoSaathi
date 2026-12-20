import asyncio
import base64
from unittest.mock import Mock, patch

import requests

import exotel
from app.db.models import Role
from tests.platform.base import CARRIER_TOKEN, AppTest, FakeMic

ASHA_LINE, BEN_LINE = "+915550000001", "+915550000002"


class PhoneTest(AppTest):
    """Two users, each with a phone number."""

    overrides = {"exotel_max_calls": 2}

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.admin = await self.sign_up("admin@example.com", Role.ADMIN)
        self.asha = await self.sign_up("asha@example.com")
        self.ben = await self.sign_up("ben@example.com")
        for number, user in ((ASHA_LINE, self.asha), (BEN_LINE, self.ben)):
            response = await self.client.put(
                f"/api/admin/phone-routes/{number}",
                json={"user_id": user["id"]},
                headers=self.admin["headers"],
            )
            self.assertEqual(response.status, 200)

    async def ring(self, to, sid="s1", **start):
        line = await self.client.ws_connect(
            "/exotel/ws", headers={"Authorization": f"Bearer {CARRIER_TOKEN}"}
        )
        fields = {"stream_sid": sid, "call_sid": f"c-{sid}", "from": "+910000005678", "to": to}
        await line.send_json({"event": "start", "start": fields | start})
        return line

    async def set_history(self, user, enabled):
        response = await self.client.patch(
            "/api/me", json={"save_history": enabled}, headers=user["headers"]
        )
        self.assertEqual(response.status, 200)

    async def records(self, user):
        response = await self.client.get("/api/phone-calls", headers=user["headers"])
        return (await response.json())["items"]

    async def settled(self):
        """Every call is over and saved. A save may outlive the call that started it."""
        pages, cleanup = self.context.pages, self.context.cleanup
        await self.eventually(lambda: pages._phone_calls == 0 and not cleanup._tasks)


class CarrierTest(PhoneTest):
    async def test_two_calls_reach_only_their_own_users(self):
        pages = {
            who: await self.open_page(who_user)
            for who, who_user in (("asha", self.asha), ("ben", self.ben))
        }
        lines = {}
        for who, number in (("asha", ASHA_LINE), ("ben", "05550000002")):
            lines[who] = await self.ring(number, sid=who)
            await self.until(pages[who], "carrier")
        for who, mic in zip(("asha", "ben"), FakeMic.instances, strict=True):
            await mic.on_text(f"hello {who}", "en-IN", 40, 900)
            self.assertEqual((await self.until(pages[who], "transcript"))["text"], f"hello {who}")
        await pages["ben"].send_json({"type": "reply", "text": "yes"})
        media = await lines["ben"].receive_json(timeout=5)
        self.assertEqual(media["stream_sid"], "ben")
        with self.assertRaises(TimeoutError):
            async with asyncio.timeout(0.3):
                await lines["asha"].receive()

    async def test_the_call_is_recorded_for_its_owner_without_the_number(self):
        await self.set_history(self.asha, True)
        page = await self.open_page(self.asha)
        line = await self.ring(ASHA_LINE)
        await self.until(page, "carrier")
        await line.send_json({"event": "stop"})
        await self.closed_with(line)
        await self.settled()
        [record] = await self.records(self.asha)
        self.assertEqual(record["end_reason"], "caller_hangup")
        self.assertEqual(record["caller_masked"], "••••5678")
        self.assertEqual(await self.records(self.ben), [])

    async def test_calls_that_cannot_be_placed_are_ended(self):
        await self.open_page(self.asha)
        for to, start in (
            ("+919999999999", {}),  # nobody owns it
            (BEN_LINE, {}),  # the owner has no page open
            (ASHA_LINE, {"stream_sid": "../../evil"}),
            (None, {}),
            (["x"], {"from": {}}),
        ):
            line = await self.ring(to, **start)
            self.assertIsNotNone(await self.closed_with(line), to)
        self.assertEqual(FakeMic.instances, [])

    async def test_junk_events_do_not_end_the_call(self):
        page = await self.open_page(self.asha)
        line = await self.ring(ASHA_LINE)
        await self.until(page, "carrier")
        for junk in ("{", "[]", '{"event":"media","media":"x"}', '{"event":"media"}'):
            await line.send_str(junk)
        # A second start must not move the call to somebody else.
        await line.send_json({"event": "start", "start": {"stream_sid": "s2", "to": BEN_LINE}})
        payload = base64.b64encode(b"\x01\x00" * 512).decode()
        await line.send_json({"event": "media", "media": {"payload": payload}})
        await self.eventually(lambda: FakeMic.instances[-1].received)
        self.assertEqual(len(FakeMic.instances), 1)

    async def test_silent_connections_time_out(self):
        page = await self.open_page(self.asha)
        with patch.object(exotel, "START_TIMEOUT_S", 0.1):
            line = await self.client.ws_connect(f"/exotel/ws?token={CARRIER_TOKEN}")
            await self.closed_with(line)
        with patch.object(exotel, "IDLE_TIMEOUT_S", 0.1):
            await self.ring(ASHA_LINE)
            self.assertEqual((await self.until(page, "carrier"))["state"], "live")
            self.assertEqual((await self.until(page, "carrier"))["state"], "ended")
        await self.eventually(lambda: self.context.pages._phone_calls == 0)

    async def test_the_number_of_calls_is_limited(self):
        await self.open_page(self.asha)
        headers = {"Authorization": f"Bearer {CARRIER_TOKEN}"}
        for _ in range(2):
            await self.client.ws_connect("/exotel/ws", headers=headers)
        response = await self.client.get("/exotel/ws", headers=headers)
        self.assertEqual(response.status, 409)

    async def test_page_audio_is_not_mixed_into_the_phone_call(self):
        page = await self.open_page(self.asha)
        await self.ring(ASHA_LINE)
        await self.until(page, "carrier")
        await page.send_bytes(b"\x05" * 1024)
        await page.send_json({"type": "set_voice", "mode": "default"})
        await self.until(page, "voice")
        self.assertEqual(FakeMic.instances[-1].received, b"")

    async def test_the_carrier_token_is_not_a_user_login(self):
        response = await self.client.get(
            "/api/me", headers={"Authorization": f"Bearer {CARRIER_TOKEN}"}
        )
        self.assertEqual(response.status, 401)


class HangupRetryTest(AppTest):
    async def test_a_transient_failure_is_retried_once_without_following_redirects(self):
        answers = [requests.ConnectionError("down"), Mock(status_code=200)]
        with (
            patch.object(requests, "post", side_effect=answers) as post,
            patch.object(exotel.time, "sleep"),
        ):
            self.assertEqual(exotel._post_hangup("https://example.invalid", {}), 200)
        self.assertEqual(post.call_count, 2)
        self.assertFalse(post.call_args.kwargs["allow_redirects"])
