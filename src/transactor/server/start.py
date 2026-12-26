"""Starts the API with real settings."""

import structlog
import uvicorn

from transactor.server.api.app import create_app
from transactor.server.api.callers import Services
from transactor.server.api.limits import RateLimit
from transactor.server.logins import Logins, PublishedKeys
from transactor.server.settings import ServerSettings


def serve(host: str, port: int) -> None:
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.dict_tracebacks,
            structlog.processors.JSONRenderer(),
        ]
    )
    settings = ServerSettings.load()
    exchange = settings.exchange()
    services = Services(
        exchange=exchange,
        logins=Logins(
            settings.login_issuer, settings.login_audience, PublishedKeys(settings.login_keys_url)
        ),
        rate_limit=RateLimit(settings.requests_per_second),
    )
    app = create_app(services, largest_request=settings.largest_request)
    try:
        uvicorn.run(app, host=host, port=port, access_log=False)
    finally:
        exchange.database.close()
