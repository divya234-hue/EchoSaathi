import asyncio
import uuid

from tests.platform.base import AppTest, FakeMic


class HistoryTest(AppTest):
    async def talk(self, user, text="Come at ten tomorrow", then="end_call"):
        page = await self.open_page(user)
        await page.send_json({"type": "start_capture"})
        await self.until(page, "capture")
        await FakeMic.instances[-1].on_text(text, "en-IN", 40, 900)
        await self.until(page, "transcript")
        if then == "end_call":
            await page.send_json({"type": "end_call"})
            await self.until(page, "summary")
        await page.close()
        await self.eventually(lambda: not self.context.pages.has_pages())

    async def save_history(self, user):
        response = await self.client.patch(
            "/api/me", json={"save_history": True}, headers=user["headers"]
        )
        self.assertTrue((await response.json())["save_history"])

    async def listed(self, user):
        response = await self.client.get("/api/conversations", headers=user["headers"])
        return (await response.json())["items"]

    async def test_nothing_is_kept_unless_the_user_asks(self):
        user = await self.sign_up()
        await self.talk(user)
        self.assertEqual(await self.listed(user), [])

    async def test_a_kept_conversation_can_be_read_and_deleted(self):
        user = await self.sign_up()
        await self.save_history(user)
        await self.talk(user)
        [saved] = await self.listed(user)
        path = f"/api/conversations/{saved['id']}"
        detail = await (await self.client.get(path, headers=user["headers"])).json()
        self.assertEqual(detail["messages"][0]["text"], "Come at ten tomorrow")
        self.assertEqual(detail["summary"]["agreed"], "Come at ten tomorrow")
        self.assertEqual((await self.client.delete(path, headers=user["headers"])).status, 204)
        self.assertEqual(await self.listed(user), [])

    async def test_closing_the_tab_also_keeps_the_conversation(self):
        user = await self.sign_up()
        await self.save_history(user)
        await self.talk(user, then="close")
        async with asyncio.timeout(5):
            while not await self.listed(user):  # saved just after the page has gone
                await asyncio.sleep(0.02)

    async def test_one_user_cannot_reach_anothers_conversation(self):
        asha = await self.sign_up()
        await self.save_history(asha)
        await self.talk(asha)
        [saved] = await self.listed(asha)
        ben = await self.sign_up("ben@example.com")
        self.assertEqual(await self.listed(ben), [])
        for method in ("GET", "DELETE"):
            theirs = await self.client.request(
                method, f"/api/conversations/{saved['id']}", headers=ben["headers"]
            )
            missing = await self.client.request(
                method, f"/api/conversations/{uuid.uuid4()}", headers=ben["headers"]
            )
            self.assertEqual((theirs.status, missing.status), (404, 404))
        self.assertEqual(len(await self.listed(asha)), 1)

    async def test_pagination_limits_are_enforced(self):
        user = await self.sign_up()
        for query in ("limit=0", "limit=101", "offset=-1", "limit=x", "sort=email"):
            response = await self.client.get(f"/api/conversations?{query}", headers=user["headers"])
            self.assertEqual(response.status, 422, query)
