"""Everything a request handler may need, built once at startup and passed in."""

from dataclasses import dataclass, field

from aiohttp import web

from app.core.background import Cleanup
from app.core.config import Settings
from app.core.errors import NotFound
from app.core.ratelimit import RateLimiter
from app.core.security import TicketStore
from app.db.engine import Database
from app.services.admin import AdminService
from app.services.auth import AuthService
from app.services.history import HistoryService
from app.services.metrics import MetricsHistory
from app.services.translation import TranslationService
from app.websocket.registry import PageRegistry


@dataclass(frozen=True)
class Accounts:
    """Present only when sign-in is enabled; without it there is no database."""

    database: Database
    auth: AuthService
    history: HistoryService
    admin: AdminService


@dataclass(frozen=True)
class Context:
    settings: Settings
    pages: PageRegistry
    accounts: Accounts | None = None
    limiter: RateLimiter = field(default_factory=RateLimiter)
    tickets: TicketStore = field(default_factory=TicketStore)
    cleanup: Cleanup = field(default_factory=Cleanup)
    metrics: MetricsHistory = field(default_factory=lambda: MetricsHistory(None, 14))
    translation: TranslationService | None = None

    def require_accounts(self) -> Accounts:
        if self.accounts is None:
            raise NotFound("Accounts are turned off on this server.", code="accounts_disabled")
        return self.accounts


CONTEXT = web.AppKey("context", Context)


def build_context(settings: Settings) -> Context:
    accounts = None
    if settings.auth_required:
        database = Database(settings.database_url, settings.database_pool_size)
        accounts = Accounts(
            database,
            AuthService(database, settings),
            HistoryService(database),
            AdminService(database),
        )
    return Context(
        settings,
        PageRegistry(settings.ws_max_connections_per_user, settings.exotel_max_calls),
        accounts,
        metrics=MetricsHistory(
            accounts.database if accounts else None, settings.metrics_retention_days
        ),
        translation=TranslationService(settings),
    )
