"""Configuration, logging, health, headers, migrations and the command line."""

import io
import json
import logging
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

import server
from app import cli
from app.core.config import ConfigError, Settings
from app.core.errors import RateLimited
from app.core.logging import JsonFormatter, TextFormatter, redact
from app.core.ratelimit import RateLimiter
from app.db.engine import Database, expected_revision, migrate
from app.db.models import Base
from tests.platform.base import AppTest

SECRET = "s" * 32
PRODUCTION = {
    "APP_ENV": "production",
    "JWT_SECRET": SECRET,
    "DATABASE_URL": "postgresql://u:p@db/app",
}


class ConfigTest(unittest.TestCase):
    def test_production_refuses_unsafe_settings(self):
        Settings.from_env(PRODUCTION)
        for change in (
            {"JWT_SECRET": ""},
            {"JWT_SECRET": "short"},
            {"AUTH_REQUIRED": "0"},
            {"DATABASE_URL": ""},
            {"ALLOWED_ORIGINS": "*"},
        ):
            with self.assertRaises(ConfigError, msg=change):
                Settings.from_env(PRODUCTION | change)

    def test_production_defaults_are_the_strict_ones(self):
        settings = Settings.from_env(PRODUCTION)
        self.assertFalse(settings.registration_open)
        self.assertTrue(settings.cookie_secure)
        self.assertEqual(settings.log_format, "json")

    def test_errors_do_not_quote_secrets(self):
        with self.assertRaises(ConfigError) as caught:
            Settings.from_env(PRODUCTION | {"JWT_SECRET": "tiny-secret", "PORT": "x"})
        self.assertNotIn("tiny-secret", str(caught.exception))
        self.assertNotIn(SECRET, repr(Settings.from_env(PRODUCTION)))

    def test_without_sign_in_the_server_stays_on_this_machine(self):
        self.assertTrue(Settings.from_env({"AUTH_REQUIRED": "0"}).loopback_only)

    def test_tls_needs_two_files(self):
        self.assertIsNone(server.tls_context([]))
        with self.assertRaises(SystemExit):
            server.tls_context(["--tls", "cert.pem"])


class LoggingTest(unittest.TestCase):
    def test_secrets_and_numbers_are_removed(self):
        for text, secret in (
            ("Authorization: Bearer abc.def", "abc.def"),
            ("GET /exotel/ws?token=hunter2&x=1", "hunter2"),
            ("GET /exotel/ws/hunter2", "hunter2"),
            ("postgresql://app:hunter2@db/app", "hunter2"),
            ("call from +915550001234", "555000"),
            ('{"password": "hunter2"}', "hunter2"),
        ):
            self.assertNotIn(secret, redact(text))

    def test_both_formats_carry_fields_and_redact_them(self):
        record = logging.makeLogRecord(
            {"msg": "event", "levelname": "INFO", "access_token": "abc", "count": 3}
        )
        entry = json.loads(JsonFormatter().format(record))
        self.assertEqual((entry["event"], entry["count"]), ("event", 3))
        self.assertEqual(entry["access_token"], "[redacted]")
        self.assertNotIn("abc", TextFormatter().format(record))


class RateLimiterTest(unittest.TestCase):
    def test_the_window_slides_per_key(self):
        now = [0.0]
        limiter = RateLimiter(lambda: now[0])
        limiter.check("a", 1, 10)
        limiter.check("b", 1, 10)
        with self.assertRaises(RateLimited):
            limiter.check("a", 1, 10)
        now[0] = 10.1
        limiter.check("a", 1, 10)


class MigrationTest(unittest.TestCase):
    def test_migrations_build_exactly_the_models(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            path = os.path.join(folder, "m.db").replace("\\", "/")
            migrate(f"sqlite+aiosqlite:///{path}")
            engine = create_engine(f"sqlite:///{path}")
            with engine.connect() as connection:
                context = MigrationContext.configure(connection, opts={"compare_type": False})
                self.assertEqual(compare_metadata(context, Base.metadata), [])
            engine.dispose()


class CommandLineTest(unittest.TestCase):
    def test_an_administrator_can_be_created_and_changed(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            url = f"sqlite:///{folder}/cli.db".replace("\\", "/")
            env = patch.dict(os.environ, {"DATABASE_URL": url, "AUTH_REQUIRED": "1"})

            def run(*argv, stdin="long enough password\n"):
                out = io.StringIO()
                with (
                    env,
                    patch("sys.argv", ["cli", *argv]),
                    patch("sys.stdin", io.StringIO(stdin)),
                    redirect_stdout(out),
                ):
                    cli.main()
                return out.getvalue()

            self.assertIn("admin", run("create-user", "A@example.com", "--role", "admin"))
            self.assertIn("operator", run("set-role", "a@example.com", "operator"))
            for argv in (("set-role", "no@example.com", "user"), ("create-user", "a@example.com")):
                with self.assertRaises(SystemExit):
                    run(*argv)
            with self.assertRaises(SystemExit):
                run("create-user", "b@example.com", stdin="short\n")


class OperationsTest(AppTest):
    overrides = {"metrics_token": "metrics-secret"}

    async def test_health_and_readiness(self):
        self.assertEqual((await self.client.get("/healthz")).status, 200)
        self.assertEqual((await self.client.get("/readyz")).status, 200)

        async def down():
            raise OSError("down")

        with patch.object(self.context.accounts.database, "ping", down):
            with self.assertLogs("app.api.system", "ERROR"):
                self.assertEqual((await self.client.get("/readyz")).status, 503)
            self.assertEqual((await self.client.get("/healthz")).status, 200)

    async def test_readiness_checks_the_schema_is_migrated(self):
        response = await self.client.get("/readyz")
        self.assertEqual(await response.json(), {"status": "ok", "database": "ok", "schema": "ok"})
        self.assertEqual(await self.context.accounts.database.schema_revision(), "0002")

        # The code expects a newer migration than the database has.
        with (
            patch("app.api.system.expected_revision", return_value="9999"),
            self.assertLogs("app.api.system", "ERROR") as logs,
        ):
            response = await self.client.get("/readyz")
        self.assertEqual(response.status, 503)
        body = await response.text()
        self.assertEqual(
            json.loads(body), {"status": "unavailable", "database": "ok", "schema": "outdated"}
        )
        self.assertNotIn("9999", body)  # revisions go to the log only
        self.assertNotIn("0002", body)
        self.assertIn("readiness.schema_outdated", logs.output[0])

        # Never migrated at all.
        async def unmigrated():
            return None

        with (
            patch.object(self.context.accounts.database, "schema_revision", unmigrated),
            self.assertLogs("app.api.system", "ERROR"),
        ):
            self.assertEqual((await self.client.get("/readyz")).status, 503)

    async def test_an_unmigrated_database_has_no_revision(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            empty = Database(f"sqlite+aiosqlite:///{folder}/empty.db")
            try:
                self.assertIsNone(await empty.schema_revision())
            finally:
                await empty.close()

    def test_the_expected_revision_is_the_newest_migration(self):
        self.assertEqual(expected_revision(), "0002")

    async def test_metrics_need_their_token_and_hold_no_paths(self):
        await self.client.get("/exotel/ws/some-guess")
        self.assertEqual((await self.client.get("/metrics")).status, 401)
        response = await self.client.get(
            "/metrics", headers={"Authorization": "Bearer metrics-secret"}
        )
        text = await response.text()
        self.assertIn("http_requests_total", text)
        self.assertNotIn("some-guess", text)

    async def test_security_headers_and_request_ids(self):
        response = await self.client.get("/api/config", headers={"X-Request-ID": "abcdef123456"})
        self.assertEqual(response.headers["X-Request-ID"], "abcdef123456")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        odd = await self.client.get("/api/config", headers={"X-Request-ID": "a b<c>"})
        self.assertNotIn("<", odd.headers["X-Request-ID"])

    async def test_errors_are_json_without_internals(self):
        missing = await self.client.get("/api/nope")
        self.assertEqual((await missing.json())["error"]["code"], "not_found")

        async def broken(*_):
            raise RuntimeError("internal detail")

        with (
            patch.object(self.context.accounts.auth, "login", broken),
            self.assertLogs("app.http", "ERROR"),
        ):
            response = await self.client.post(
                "/api/auth/login", json={"email": "a@example.com", "password": "x"}
            )
        self.assertEqual(response.status, 500)
        self.assertNotIn("internal detail", await response.text())

    async def test_large_bodies_and_other_content_types_are_refused(self):
        big = await self.client.post("/api/auth/login", json={"email": "x" * 70_000})
        self.assertEqual(big.status, 413)
        form = await self.client.post("/api/auth/login", data={"email": "a@example.com"})
        self.assertEqual(form.status, 415)
