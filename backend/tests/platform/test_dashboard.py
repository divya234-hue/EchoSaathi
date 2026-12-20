"""Searching, filtering and paging saved conversations, and who may see them."""

import uuid
from datetime import UTC, datetime, timedelta

from app.services.history import FinishedCall
from tests.platform.base import AppTest

DAY = datetime(2026, 3, 10, 9, 0, tzinfo=UTC)


class DashboardTest(AppTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.history = self.context.require_accounts().history
        self.asha = await self.sign_up()
        await self.set_history(self.asha, True)

    async def set_history(self, user, enabled):
        response = await self.client.patch(
            "/api/me", json={"save_history": enabled}, headers=user["headers"]
        )
        self.assertEqual(response.status, 200)

    async def add(self, user, text="Hello", started=DAY, who="Clinic", agreed="Ten"):
        return await self.history.save(
            uuid.UUID(user["id"]),
            FinishedCall(
                channel="talk",
                started_at=started,
                ended_at=started + timedelta(minutes=3),
                lines=[{"who": "caller", "text": text, "lang": "en-IN"}],
                summary={"who": who, "agreed": agreed, "next": "Call back"},
            ),
        )

    async def find(self, user=None, **params):
        response = await self.client.get(
            "/api/conversations", params=params, headers=(user or self.asha)["headers"]
        )
        self.assertEqual(response.status, 200, await response.text())
        return await response.json()

    async def found(self, user=None, **params):
        return {item["id"] for item in (await self.find(user, **params))["items"]}

    # --- search and dates ----------------------------------------------------

    async def test_search_covers_the_summary_and_everything_said(self):
        spoken = str(await self.add(self.asha, text="The Parcel is here", who="Courier"))
        summary = str(await self.add(self.asha, who="Dr Rao", agreed="Bring the parcel slip"))
        hindi = str(await self.add(self.asha, text="कल दस बजे आइए", who="डॉक्टर साहब"))
        self.assertEqual(await self.found(q="parcel"), {spoken, summary})
        self.assertEqual(await self.found(q="  PARCEL "), {spoken, summary})
        self.assertEqual(await self.found(q="डॉक्टर"), {hindi})
        self.assertEqual(await self.found(q="दस बजे"), {hindi})
        self.assertEqual(await self.found(q="nothing like this"), set())
        self.assertEqual(len(await self.found(q="   ")), 3)

    async def test_wildcards_and_quotes_are_ordinary_text(self):
        percent = str(await self.add(self.asha, text="A 50% discount"))
        under = str(await self.add(self.asha, text="file_name"))
        await self.add(self.asha, text="plain")
        self.assertEqual(await self.found(q="%"), {percent})
        self.assertEqual(await self.found(q="_"), {under})
        self.assertEqual(await self.found(q="' OR 1=1 --"), set())

    async def test_dates_include_the_start_and_exclude_the_end(self):
        first = str(await self.add(self.asha, started=DAY))
        second = str(await self.add(self.asha, started=DAY + timedelta(days=1)))
        next_day = (DAY + timedelta(days=1)).isoformat()
        self.assertEqual(await self.found(**{"from": DAY.isoformat(), "to": next_day}), {first})
        self.assertEqual(await self.found(**{"from": next_day}), {second})
        # The same moment written in another time zone.
        self.assertEqual(await self.found(**{"from": "2026-03-11T14:30:00+05:30"}), {second})

    async def test_unusable_filters_are_refused(self):
        for params in (
            {"q": "x" * 101},
            {"q": "a\x00b"},
            {"from": "yesterday"},
            {"from": "2026-03-10T00:00:00"},  # no time zone: whose midnight?
            {"from": "2026-03-11T00:00:00Z", "to": "2026-03-10T00:00:00Z"},
            {"user_id": str(uuid.uuid4())},
        ):
            response = await self.client.get(
                "/api/conversations", params=params, headers=self.asha["headers"]
            )
            self.assertEqual(response.status, 422, params)

    async def test_pages_are_newest_first_and_count_only_matches(self):
        for day in range(5):
            await self.add(self.asha, text="visit", started=DAY + timedelta(days=day))
        await self.add(self.asha, text="other")
        pages = [await self.find(q="visit", limit=2, offset=offset) for offset in (0, 2, 4, 6)]
        self.assertEqual([len(page["items"]) for page in pages], [2, 2, 1, 0])
        self.assertEqual({page["total"] for page in pages}, {5})
        starts = [item["started_at"] for page in pages for item in page["items"]]
        self.assertEqual(starts, sorted(set(starts), reverse=True))

    # --- isolation -----------------------------------------------------------

    async def test_search_never_reaches_another_users_conversations(self):
        mine = str(await self.add(self.asha, text="shared words"))
        ben = await self.sign_up("ben@example.com")
        self.assertEqual(await self.find(ben, q="shared"), await self.find(ben, q="none"))
        await self.set_history(ben, True)
        theirs = str(await self.add(ben, text="shared words"))
        self.assertEqual(await self.found(q="shared"), {mine})
        self.assertEqual(await self.found(ben, q="shared", **{"from": DAY.isoformat()}), {theirs})
        self.assertEqual((await self.find(ben, q="shared"))["total"], 1)

    async def test_an_administrator_sees_only_their_own(self):
        saved = await self.add(self.asha)
        from app.db.models import Role

        admin = await self.sign_up("admin@example.com", Role.ADMIN)
        self.assertEqual(await self.found(admin), set())
        for method in ("GET", "DELETE"):
            response = await self.client.request(
                method, f"/api/conversations/{saved}", headers=admin["headers"]
            )
            self.assertEqual(response.status, 404)

    async def test_history_needs_a_sign_in(self):
        saved = await self.add(self.asha)
        for method, path in (
            ("GET", "/api/conversations?q=hello"),
            ("GET", f"/api/conversations/{saved}"),
            ("DELETE", f"/api/conversations/{saved}"),
        ):
            self.assertEqual((await self.client.request(method, path)).status, 401)
        self.assertEqual(len(await self.found()), 1)

    # --- the setting ---------------------------------------------------------

    async def test_turning_history_off_stops_saving_but_keeps_access(self):
        kept = await self.add(self.asha)
        await self.set_history(self.asha, False)
        self.assertIsNone(await self.add(self.asha, text="not for keeping"))
        self.assertEqual(await self.found(), {str(kept)})
        response = await self.client.delete(
            f"/api/conversations/{kept}", headers=self.asha["headers"]
        )
        self.assertEqual(response.status, 204)
        self.assertEqual(await self.found(), set())

    async def test_a_late_summary_is_not_written_after_history_is_turned_off(self):
        kept = await self.add(self.asha)
        await self.set_history(self.asha, False)
        better = {"who": "New words", "agreed": "x", "next": "y"}
        await self.history.update_summary(uuid.UUID(self.asha["id"]), kept, better)
        self.assertEqual((await self.find())["items"][0]["summary"]["who"], "Clinic")
        await self.set_history(self.asha, True)
        await self.history.update_summary(uuid.UUID(self.asha["id"]), kept, better)
        self.assertEqual((await self.find())["items"][0]["summary"]["who"], "New words")
