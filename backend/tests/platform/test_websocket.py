import json

from app.core.security import AccessClaims
from app.db.models import Role
from app.websocket import handler
from tests.platform.base import AppTest, FakeMic

FRAME = b"\x01\x02" * 512


class AdmissionTest(AppTest):
    async def ticket(self, user):
        response = await self.client.post("/api/ws-ticket", headers=user["headers"])
        return (await response.json())["ticket"]

    async def status(self, **kwargs):
        response = await self.client.get("/ws", **kwargs)
        return response.status

    async def test_a_page_must_sign_in(self):
        self.assertEqual(await self.status(), 401)
        self.assertEqual(await self.status(headers={"Authorization": "Bearer x"}), 401)
        self.assertEqual(FakeMic.instances, [])

    async def test_a_ticket_opens_one_connection(self):
        ticket = await self.ticket(await self.sign_up())
        protocols = ("echosaathi.v1", f"ticket.{ticket}")
        ws = await self.client.ws_connect("/ws?mode=talk", protocols=protocols)
        self.assertEqual(ws.protocol, "echosaathi.v1")  # the ticket is never echoed
        self.assertEqual((await ws.receive_json())["type"], "hello")
        again = {"Sec-WebSocket-Protocol": ", ".join(protocols)}
        self.assertEqual(await self.status(headers=again), 401)

    async def test_a_ticket_expires(self):
        user = await self.sign_up()
        now = [0.0]
        self.context.tickets._clock = lambda: now[0]
        ticket = await self.ticket(user)
        now[0] = 31.0
        with self.assertRaises(Exception) as caught:
            self.context.tickets.redeem(ticket)
        self.assertEqual(caught.exception.status, 401)

    async def test_another_website_cannot_connect(self):
        user = await self.sign_up()
        headers = user["headers"] | {"Origin": "https://evil.example"}
        self.assertEqual(await self.status(headers=headers), 403)

    async def test_only_trusted_roles_may_use_the_server_microphone(self):
        user = await self.sign_up()
        self.assertEqual((await self.open_page(user, "server")).hello["mode"], "talk")
        operator = await self.sign_up("op@example.com", Role.OPERATOR)
        self.assertEqual((await self.open_page(operator, "server")).hello["mode"], "server")

    async def test_the_oldest_page_gives_way_when_there_are_too_many(self):
        user = await self.sign_up()
        pages = [await self.open_page(user) for _ in range(4)]
        self.assertEqual(await self.closed_with(pages[0]), 4409)
        self.assertFalse(pages[1].closed)

    async def test_signing_out_closes_that_sessions_pages_only(self):
        user = await self.sign_up()
        other = await self.sign_up("ben@example.com", client=await self.new_client())
        mine, theirs = await self.open_page(user), await self.open_page(other)
        await self.client.post("/api/auth/logout", headers={"X-Requested-With": "echosaathi"})
        self.assertEqual(await self.closed_with(mine), 4401)
        await theirs.send_json({"type": "set_voice", "mode": "default"})
        await self.until(theirs, "voice")


class ProtocolTest(AppTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.ws = await self.open_page(await self.sign_up())

    async def still_works(self):
        await self.ws.send_json({"type": "set_voice", "mode": "default"})
        await self.until(self.ws, "voice")

    async def test_junk_is_ignored(self):
        for junk in ("", "{", "[]", "5", "null", '{"type":"nope"}', '{"type":[]}', "[" * 5000):
            await self.ws.send_str(junk)
        await self.still_works()

    async def test_wrong_contents_get_an_error_and_the_call_goes_on(self):
        for bad in ({"type": "reply", "text": 5}, {"type": "reply", "text": "x" * 501}):
            await self.ws.send_json(bad)
            error = await self.until(self.ws, "error")
            self.assertEqual(error["code"], "invalid_message")
        await self.still_works()
        self.assertEqual(self.spoken, [])

    async def test_persistent_junk_closes_the_connection(self):
        for _ in range(handler.MAX_VIOLATIONS):
            await self.ws.send_str("{")
        self.assertEqual(await self.closed_with(self.ws), 1008)

    async def test_a_message_flood_closes_the_connection(self):
        for _ in range(60):
            await self.ws.send_json({"type": "nope"})
        self.assertEqual(await self.closed_with(self.ws), 1008)

    async def test_an_oversized_message_closes_the_connection(self):
        await self.ws.send_str(json.dumps({"type": "reply", "text": "x" * 70_000}))
        self.assertEqual(await self.closed_with(self.ws), 1009)

    async def test_a_resent_reply_is_spoken_once(self):
        for _ in range(2):
            await self.ws.send_json({"type": "reply", "text": "hello", "id": "r1"})
        await self.until(self.ws, "speak")
        await self.still_works()
        self.assertEqual(self.spoken, ["hello"])

    async def test_audio_floods_are_dropped_not_queued(self):
        await self.ws.send_json({"type": "start_capture"})
        await self.until(self.ws, "capture")
        for _ in range(400):
            await self.ws.send_bytes(FRAME)
        await self.still_works()
        self.assertLess(len(FakeMic.instances[-1].received) // len(FRAME), 330)


class SpeechStateTest(AppTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.ws = await self.open_page(await self.sign_up())

    async def test_capture_is_ready_only_when_the_provider_is(self):
        original = FakeMic.wait_ready

        async def never(mic, timeout):
            return False

        FakeMic.wait_ready = never
        self.addCleanup(setattr, FakeMic, "wait_ready", original)
        await self.ws.send_json({"type": "start_capture"})
        self.assertEqual((await self.until(self.ws, "capture"))["state"], "error")

    async def test_an_interruption_and_recovery_are_shown(self):
        await self.ws.send_json({"type": "start_capture"})
        await self.until(self.ws, "capture")
        mic = FakeMic.instances[-1]
        for state in ("reconnecting", "ready"):
            await mic.on_state(state)
            self.assertEqual((await self.until(self.ws, "stt"))["state"], state)

    async def test_the_user_can_try_again_after_a_failure(self):
        await self.ws.send_json({"type": "start_capture"})
        await self.until(self.ws, "capture")
        await FakeMic.instances[-1].on_state("failed")
        self.assertEqual((await self.until(self.ws, "capture"))["state"], "error")
        await self.ws.send_json({"type": "start_capture"})
        self.assertEqual((await self.until(self.ws, "capture"))["state"], "ready")
        self.assertEqual(len(FakeMic.instances), 2)

    async def test_leaving_stops_the_microphone(self):
        await self.ws.send_json({"type": "start_capture"})
        await self.until(self.ws, "capture")
        await self.ws.close()
        await self.eventually(lambda: FakeMic.instances[-1].stopped)
        await self.eventually(lambda: not self.context.pages.has_pages())

    async def test_a_provider_failure_is_not_shown_word_for_word(self):
        import tts

        async def broken(*_, **__):
            raise RuntimeError("secret provider detail")

        tts.stream_pcm = broken  # restored by the patch in setUp
        await self.ws.send_json({"type": "reply", "text": "hello"})
        error = await self.until(self.ws, "error")
        self.assertEqual(error["code"], "tts_failed")
        self.assertNotIn("secret", error["message"])


class TicketStoreTest(AppTest):
    async def test_guesses_are_refused(self):
        self.context.tickets.issue(AccessClaims(None, None))
        with self.assertRaises(Exception) as caught:
            self.context.tickets.redeem("guess")
        self.assertEqual(caught.exception.status, 401)
