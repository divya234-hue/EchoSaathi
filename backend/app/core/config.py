"""All configuration, read from the environment in one place.

`Settings` describes the application and is fixed at startup. The provider
configurations are read when used, so a provider can be switched on without
every caller having to know which variables it needs.
"""

import os
import uuid
from collections.abc import Mapping
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.core.env import BACKEND_DIR
from app.core.languages import TRANSLATABLE

Env = Mapping[str, str]

DEFAULT_SQLITE_URL = f"sqlite+aiosqlite:///{(BACKEND_DIR / 'data' / 'echosaathi.db').as_posix()}"
MIN_SECRET_LENGTH = 32
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class ConfigError(RuntimeError):
    """The environment does not describe a configuration that is safe to run."""


def _flag(env: Env, name: str, default: bool) -> bool:
    value = env.get(name, "").strip().lower()
    if not value:
        return default
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} must be 1 or 0")


def normalise_database_url(url: str) -> str:
    """Hosts hand out `postgres://`; SQLAlchemy's async engine needs a driver."""
    drivers = {
        "postgres": "postgresql+asyncpg",
        "postgresql": "postgresql+asyncpg",
        "sqlite": "sqlite+aiosqlite",
    }
    scheme, separator, rest = url.partition("://")
    return f"{drivers.get(scheme, scheme)}{separator}{rest}"


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    environment: Literal["development", "production"] = "development"
    host: str = "127.0.0.1"
    port: int = Field(default=8080, ge=0, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "text"] = "text"

    phone_line: bool = False
    summary_llm: bool = True

    auth_required: bool = True
    jwt_secret: str = Field(default="", repr=False)
    access_token_ttl_s: int = Field(default=900, ge=60, le=3600)
    refresh_token_ttl_s: int = Field(default=14 * 86400, ge=3600)
    # Two tabs, or a page closed mid-refresh, can present a token that was
    # rotated a moment ago. Inside this window that is not treated as theft.
    refresh_reuse_grace_s: int = Field(default=10, ge=0, le=60)
    registration_open: bool = True
    cookie_secure: bool = False

    database_url: str = Field(default=DEFAULT_SQLITE_URL, repr=False)
    database_pool_size: int = Field(default=5, ge=1, le=100)

    allowed_origins: tuple[str, ...] = ()
    trust_proxy: bool = False
    metrics_token: str = Field(default="", repr=False)

    ws_max_connections_per_user: int = Field(default=3, ge=1)
    ws_max_session_s: int = Field(default=3600, ge=60)
    exotel_max_calls: int = Field(default=1, ge=1)
    # Days of per-minute metrics kept in the database for the admin metrics API.
    metrics_retention_days: int = Field(default=14, ge=1, le=90)

    # Transcript translation (Phase 4). Off unless asked for: its quality has not
    # been reviewed by native speakers, and it sends transcripts to the model provider.
    translation_enabled: bool = False
    translation_timeout_s: float = Field(default=5.0, gt=0, le=15)
    # Requests in flight across the whole process; each holds one of its own threads.
    translation_max_concurrent: int = Field(default=4, ge=1, le=16)
    translation_per_call: int = Field(default=2, ge=1, le=4)
    translation_languages: tuple[str, ...] = ("en", "hi")

    @property
    def production(self) -> bool:
        return self.environment == "production"

    @property
    def loopback_only(self) -> bool:
        return self.host in LOOPBACK_HOSTS

    @model_validator(mode="after")
    def _safe_combination(self) -> Self:
        for origin in self.allowed_origins:
            parts = urlsplit(origin)
            if parts.scheme not in {"http", "https"} or not parts.netloc or parts.path:
                raise ValueError("ALLOWED_ORIGINS entries must look like https://app.example.com")
        if self.auth_required and len(self.jwt_secret) < MIN_SECRET_LENGTH:
            raise ValueError(f"JWT_SECRET must be at least {MIN_SECRET_LENGTH} characters")
        if self.production:
            if not self.auth_required:
                raise ValueError("AUTH_REQUIRED=0 is not allowed when APP_ENV=production")
            if self.database_url.startswith("sqlite"):
                raise ValueError("DATABASE_URL must point to PostgreSQL when APP_ENV=production")
        unknown = [code for code in self.translation_languages if code not in TRANSLATABLE]
        if unknown or len(set(self.translation_languages)) != len(self.translation_languages):
            # Names the allowed codes only: never echo what was configured.
            allowed = ", ".join(TRANSLATABLE)
            raise ValueError(f"TRANSLATION_LANGUAGES may only list: {allowed}")
        if self.translation_enabled and len(self.translation_languages) < 2:
            raise ValueError("TRANSLATION_LANGUAGES needs at least two languages")
        return self

    @classmethod
    def from_env(cls, env: Env | None = None, argv: list[str] | None = None) -> Self:
        env = os.environ if env is None else env
        argv = argv or []
        production = env.get("APP_ENV", "development") == "production"
        auth = _flag(env, "AUTH_REQUIRED", True)
        secret = env.get("JWT_SECRET", "")
        if auth and not secret and not production:
            # Good enough for a laptop: access tokens stop working on restart,
            # and the refresh cookie quietly replaces them.
            secret = uuid.uuid4().hex + uuid.uuid4().hex
        values: dict[str, object] = {
            "environment": env.get("APP_ENV") or "development",
            # Without sign-in the port is the only protection, so stay local.
            "host": env.get("HOST") or ("0.0.0.0" if auth else "127.0.0.1"),  # noqa: S104
            "log_format": env.get("LOG_FORMAT") or ("json" if production else "text"),
            "phone_line": "--phone-line" in argv or _flag(env, "PHONE_LINE", False),
            "summary_llm": _flag(env, "SUMMARY_LLM", True),
            "auth_required": auth,
            "jwt_secret": secret,
            "registration_open": _flag(env, "REGISTRATION_OPEN", not production),
            "cookie_secure": _flag(env, "COOKIE_SECURE", production),
            "database_url": normalise_database_url(env.get("DATABASE_URL") or DEFAULT_SQLITE_URL),
            "allowed_origins": tuple(
                origin.strip().rstrip("/")
                for origin in env.get("ALLOWED_ORIGINS", "").split(",")
                if origin.strip()
            ),
            "trust_proxy": _flag(env, "TRUST_PROXY", False),
            "metrics_token": env.get("METRICS_TOKEN", ""),
            "translation_enabled": _flag(env, "TRANSLATION_ENABLED", False),
        }
        if env.get("TRANSLATION_LANGUAGES"):
            values["translation_languages"] = tuple(
                code.strip().lower()
                for code in env["TRANSLATION_LANGUAGES"].split(",")
                if code.strip()
            )
        if env.get("TRANSLATION_TIMEOUT"):
            values["translation_timeout_s"] = env["TRANSLATION_TIMEOUT"]
        for field in (
            "port",
            "log_level",
            "access_token_ttl_s",
            "refresh_token_ttl_s",
            "database_pool_size",
            "ws_max_connections_per_user",
            "ws_max_session_s",
            "exotel_max_calls",
            "metrics_retention_days",
            "translation_max_concurrent",
            "translation_per_call",
        ):
            if env.get(field.upper()):
                values[field] = env[field.upper()]
        try:
            return cls.model_validate(values)
        except ValidationError as exc:
            # Pydantic's own text would include the rejected values, secrets too.
            problems = "; ".join(
                f"{'.'.join(map(str, e['loc'])) or 'configuration'}: {e['msg']}"
                for e in exc.errors(include_input=False, include_url=False)
            )
            raise ConfigError(problems) from None


_PROCESS_SESSION = f"echosaathi-{uuid.uuid4().hex[:8]}"


class LLMConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    api_key: str = Field(default="", repr=False)
    base_url: str = "https://opencode.ai/inference/go/openai/v1"
    model: str = "deepseek-v4.1-flash"
    timeout_s: float = Field(default=6.0, gt=0)
    session: str = _PROCESS_SESSION

    @classmethod
    def from_env(cls, env: Env | None = None) -> Self:
        env = os.environ if env is None else env
        names = {
            "api_key": "LLM_API_KEY",
            "base_url": "LLM_BASE_URL",
            "model": "LLM_MODEL",
            "timeout_s": "LLM_TIMEOUT",
            "session": "LLM_SESSION",
        }
        return cls.model_validate({k: env[v] for k, v in names.items() if env.get(v)})


class ExotelConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    ws_token: str = Field(default="", repr=False)
    api_key: str = Field(default="", repr=False)
    api_token: str = Field(default="", repr=False)
    account_sid: str = ""
    subdomain: str = ""
    hangup_path: str = "/v1/Accounts/{account}/Calls/{sid}/Hangup"

    @classmethod
    def from_env(cls, env: Env | None = None) -> Self:
        env = os.environ if env is None else env
        return cls.model_validate(
            {
                name: env[f"EXOTEL_{name.upper()}"]
                for name in cls.model_fields
                if env.get(f"EXOTEL_{name.upper()}")
            }
        )
