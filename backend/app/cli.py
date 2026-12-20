"""Account administration from the command line.

uv run python -m app.cli create-user you@example.com --role admin
uv run python -m app.cli set-role you@example.com operator
"""

import argparse
import asyncio
import getpass
import sys

from app.core.config import ConfigError, Settings
from app.core.env import load_env
from app.core.errors import AppError
from app.db.engine import Database, migrate
from app.db.models import Role
from app.services.admin import AdminService
from app.services.auth import AuthService

MIN_PASSWORD = 10


def read_password() -> str:
    """Prompt, or read one line from a pipe. Never an argument: those are logged."""
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\r\n")
    password = getpass.getpass("Password: ")
    if getpass.getpass("Repeat password: ") != password:
        raise SystemExit("The passwords do not match.")
    return password


async def run(args: argparse.Namespace, settings: Settings) -> None:
    database = Database(settings.database_url)
    try:
        if args.command == "create-user":
            password = read_password()
            if not MIN_PASSWORD <= len(password) <= 128:
                raise SystemExit(f"Use {MIN_PASSWORD} to 128 characters.")
            await AuthService(database, settings).create_user(args.email, password)
        user = await AdminService(database).set_role(args.email, Role(args.role))
        print(f"{user.email} is now: {user.role}")
    finally:
        await database.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="app.cli", description="Manage EchoSaathi accounts")
    commands = parser.add_subparsers(dest="command", required=True)
    roles = [role.value for role in Role]
    create = commands.add_parser("create-user", help="create an account")
    create.add_argument("email")
    create.add_argument("--role", choices=roles, default=Role.USER.value)
    change = commands.add_parser("set-role", help="change an account's role")
    change.add_argument("email")
    change.add_argument("role", choices=roles)
    args = parser.parse_args()

    load_env()
    try:
        settings = Settings.from_env()
        if settings.database_url.startswith("sqlite"):
            migrate(settings.database_url)
        asyncio.run(run(args, settings))
    except (AppError, ConfigError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
