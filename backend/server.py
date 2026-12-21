"""Start EchoSaathi: one process, one port.

    uv run python server.py                          # http://localhost:8080
    uv run python server.py --phone-line             # start with the phone-line simulation on
    uv run python server.py --tls cert.pem key.pem   # HTTPS, for a phone's microphone

Settings come from the environment or backend/.env; see docs/DEPLOYMENT.md.
"""

import logging
import ssl
import sys

from aiohttp import web

from app.core.config import ConfigError, Settings
from app.core.env import load_env
from app.core.logging import configure_logging

log = logging.getLogger("app.server")


def tls_context(argv: list[str]) -> ssl.SSLContext | None:
    """`--tls cert.pem key.pem` -> an SSLContext, or None for plain HTTP."""
    if "--tls" not in argv:
        return None
    position = argv.index("--tls")
    files = argv[position + 1 : position + 3]
    if len(files) != 2:
        raise SystemExit("--tls needs a certificate and a key: --tls cert.pem key.pem")
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(*files)
    return context


def main(argv: list[str]) -> None:
    load_env()
    try:
        settings = Settings.from_env(argv=argv)
    except ConfigError as exc:
        raise SystemExit(f"Configuration error: {exc}") from None
    configure_logging(settings.log_level, settings.log_format)
    tls = tls_context(argv)

    # Imported here because it loads the speech client, which needs GNANI_API_KEY.
    from app.main import CONNECTION_SHUTDOWN_S, make_app

    if settings.auth_required and settings.database_url.startswith("sqlite"):
        from app.db.engine import migrate

        migrate(settings.database_url)  # PostgreSQL is migrated as a deploy step
    log.info(
        "server.starting",
        extra={
            "url": f"{'https' if tls else 'http'}://localhost:{settings.port}",
            "environment": settings.environment,
            "sign_in": settings.auth_required,
            "lan": not settings.loopback_only,
        },
    )
    web.run_app(
        make_app(settings),
        host=settings.host,
        port=settings.port,
        ssl_context=tls,
        print=None,
        access_log=None,
        shutdown_timeout=CONNECTION_SHUTDOWN_S,
    )


if __name__ == "__main__":
    main(sys.argv[1:])
