from datetime import timedelta
from unittest.mock import patch

from sqlalchemy import select, update

from app.db.models import RefreshToken, Role, User, utcnow
from tests.platform.base import CSRF, PASSWORD, AppTest

COOKIE = "echosaathi_refresh"


class SignInTest(AppTest):
    def cookie(self, client=None):
        cookies = (client or self.client).session.cookie_jar
        return next((c.value for c in cookies if c.key == COOKIE), None)

    async def post(self, path, headers=CSRF, **kwargs):
        return await self.client.post(path, headers=headers, **kwargs)

    async def login(self, password=PASSWORD, email="asha@example.com"):
        return await self.client.post(
            "/api/auth/login", json={"email": email, "password": password}
        )

    async def test_passwords_are_stored_as_argon2id_hashes(self):
        await self.sign_up()
        async with self.context.require_accounts().database.session() as db:
            user = await db.scalar(select(User))
        self.assertTrue(user.password_hash.startswith("$argon2id$"))
        self.assertNotIn(PASSWORD, user.password_hash)

    async def test_the_refresh_token_is_only_in_a_protected_cookie_and_stored_hashed(self):
        response = await self.client.post(
            "/api/auth/register", json={"email": "a@example.com", "password": PASSWORD}
        )
        cookie = response.headers["Set-Cookie"]
        for attribute in ("HttpOnly", "SameSite=Strict", "Path=/api/auth"):
            self.assertIn(attribute, cookie)
        value = self.cookie()
        self.assertNotIn(value, await response.text())
        async with self.context.require_accounts().database.session() as db:
            stored = await db.scalar(select(RefreshToken.token_hash))
        self.assertNotIn(value, str(stored))

    async def test_an_email_can_register_once_whatever_its_case(self):
        await self.sign_up()
        response = await self.client.post(
            "/api/auth/register", json={"email": " ASHA@example.com", "password": PASSWORD}
        )
        self.assertEqual(response.status, 409)

    async def test_weak_input_is_rejected(self):
        for body in (
            {"email": "a@example.com", "password": "short"},
            {"email": "not-an-email", "password": PASSWORD},
            {"email": "a@example.com", "password": PASSWORD, "role": "admin"},
        ):
            response = await self.client.post("/api/auth/register", json=body)
            self.assertEqual(response.status, 422, body)

    async def test_wrong_password_and_unknown_account_look_the_same(self):
        await self.sign_up()
        wrong, unknown = await self.login("wrong"), await self.login("wrong", "no@example.com")
        self.assertEqual((wrong.status, unknown.status), (401, 401))
        self.assertEqual(
            (await wrong.json())["error"]["message"], (await unknown.json())["error"]["message"]
        )

    async def test_repeated_guesses_are_slowed_down(self):
        await self.sign_up()
        statuses = [(await self.login("wrong")).status for _ in range(6)]
        self.assertEqual(statuses, [401] * 5 + [429])
        self.assertIn("Retry-After", (await self.login("wrong")).headers)

    async def test_refresh_rotates_the_token(self):
        await self.sign_up()
        before = self.cookie()
        response = await self.post("/api/auth/refresh")
        self.assertEqual(response.status, 200)
        self.assertNotEqual(before, self.cookie())

    async def test_a_replayed_refresh_token_ends_the_session(self):
        user = await self.sign_up()
        stolen = self.cookie()
        await self.post("/api/auth/refresh")
        async with self.context.require_accounts().database.session() as db:
            await db.execute(
                update(RefreshToken)
                .where(RefreshToken.rotated_at.is_not(None))
                .values(rotated_at=utcnow() - timedelta(minutes=5))
            )
        thief = await self.new_client()
        replay = await thief.post(
            "/api/auth/refresh", headers=CSRF | {"Cookie": f"{COOKIE}={stolen}"}
        )
        self.assertEqual(replay.status, 401)
        self.assertEqual((await self.post("/api/auth/refresh")).status, 401)
        me = await self.client.get("/api/me", headers=user["headers"])
        self.assertEqual(me.status, 401)

    async def test_two_tabs_refreshing_together_both_stay_signed_in(self):
        await self.sign_up()
        old = {"Cookie": f"{COOKIE}={self.cookie()}"}
        tab = await self.new_client()
        for _ in range(2):
            response = await tab.post("/api/auth/refresh", headers=CSRF | old)
            self.assertEqual(response.status, 200)

    async def test_cookie_endpoints_need_the_csrf_header_and_our_origin(self):
        await self.sign_up()
        self.assertEqual((await self.post("/api/auth/refresh", headers={})).status, 403)
        foreign = CSRF | {"Origin": "https://evil.example"}
        self.assertEqual((await self.post("/api/auth/refresh", headers=foreign)).status, 403)

    async def test_signing_out_stops_the_access_token_at_once(self):
        user = await self.sign_up()
        self.assertEqual((await self.post("/api/auth/logout")).status, 204)
        response = await self.client.get("/api/me", headers=user["headers"])
        self.assertEqual(response.status, 401)

    async def test_an_expired_or_forged_access_token_is_refused(self):
        user = await self.sign_up()
        head, body, _ = user["token"].split(".")
        for token in (f"{head}.{body}.AAAA", "nonsense", ""):
            response = await self.client.get(
                "/api/me", headers={"Authorization": f"Bearer {token}"}
            )
            self.assertEqual(response.status, 401)
        later = utcnow() + timedelta(hours=2)
        with patch("jwt.api_jwt.datetime") as clock:
            clock.now.return_value = later
            response = await self.client.get("/api/me", headers=user["headers"])
        self.assertEqual(response.status, 401)

    async def test_deleting_an_account_needs_the_password_and_removes_it(self):
        user = await self.sign_up()
        for password, status in (("wrong", 403), (PASSWORD, 204)):
            response = await self.client.delete(
                "/api/me", json={"password": password}, headers=user["headers"]
            )
            self.assertEqual(response.status, status)
        self.assertEqual((await self.login()).status, 401)


class ClosedRegistrationTest(AppTest):
    overrides = {"registration_open": False}

    async def test_nobody_can_register(self):
        response = await self.client.post(
            "/api/auth/register", json={"email": "a@example.com", "password": PASSWORD}
        )
        self.assertEqual(response.status, 403)
        self.assertFalse((await (await self.client.get("/api/config")).json())["registration_open"])


class RoleTest(AppTest):
    async def test_admin_endpoints_refuse_everyone_else(self):
        for email, role in (("u@example.com", Role.USER), ("o@example.com", Role.OPERATOR)):
            user = await self.sign_up(email, role)
            for method, path in (
                ("GET", "/api/admin/users"),
                ("PATCH", f"/api/admin/users/{user['id']}"),
                ("GET", "/api/admin/phone-routes"),
                ("PUT", "/api/admin/phone-routes/919800000000"),
                ("DELETE", "/api/admin/phone-routes/919800000000"),
            ):
                response = await self.client.request(method, path, json={}, headers=user["headers"])
                self.assertEqual(response.status, 403, f"{role} {method} {path}")

    async def test_every_private_endpoint_needs_a_sign_in(self):
        public = {"/api/config", "/api/auth/register", "/api/auth/login", "/api/{path}"}
        checked = 0
        for route in self.app.router.routes():
            path = route.resource.canonical if route.resource else ""
            if not path.startswith("/api/") or path in public or route.method == "HEAD":
                continue
            path = path.replace("{id}", "00000000-0000-0000-0000-000000000000")
            response = await self.client.request(
                route.method, path.replace("{number}", "1"), headers=CSRF, json={}
            )
            expected = (204,) if path == "/api/auth/logout" else (401,)
            self.assertIn(response.status, expected, f"{route.method} {path}")
            checked += 1
        self.assertGreater(checked, 10)

    async def test_an_admin_can_disable_a_user_who_is_then_signed_out(self):
        admin = await self.sign_up("admin@example.com", Role.ADMIN)
        user = await self.sign_up("u@example.com")
        page = await self.open_page(user)
        response = await self.client.patch(
            f"/api/admin/users/{user['id']}", json={"is_active": False}, headers=admin["headers"]
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(await self.closed_with(page), 4401)
        self.assertEqual((await self.client.get("/api/me", headers=user["headers"])).status, 401)

    async def test_an_admin_cannot_remove_their_own_access(self):
        admin = await self.sign_up("admin@example.com", Role.ADMIN)
        response = await self.client.patch(
            f"/api/admin/users/{admin['id']}", json={"role": "user"}, headers=admin["headers"]
        )
        self.assertEqual(response.status, 409)

    async def test_users_are_listed_in_pages(self):
        admin = await self.sign_up("admin@example.com", Role.ADMIN)
        for n in range(3):
            await self.sign_up(f"u{n}@example.com")
        response = await self.client.get(
            "/api/admin/users?limit=2&offset=2", headers=admin["headers"]
        )
        body = await response.json()
        self.assertEqual((len(body["items"]), body["total"]), (2, 4))
        self.assertNotIn("password_hash", body["items"][0])
