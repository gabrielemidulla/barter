"""Starts the API and the worker with real settings."""

import signal
import threading

import uvicorn

from transactor.protocol.api import LoginInfo
from transactor.server import observability
from transactor.server.api import app as api_app
from transactor.server.api.dependencies import Services
from transactor.server.api.rate_limit import RateLimit
from transactor.server.logins import LoginPage, Logins, PublishedKeys
from transactor.server.operations import catalog
from transactor.server.settings import ServerSettings, WorkerSettings
from transactor.server.worker.loop import Worker


def serve(host: str, port: int) -> None:
    """Run the API until the server stops."""
    observability.write_logs_as_json()
    settings = ServerSettings.load()
    observability.send_telemetry("transactor-api", settings.telemetry_url)
    exchange = settings.exchange()
    secret = settings.login_client_secret_file
    services = Services(
        exchange=exchange,
        logins=Logins(
            settings.login_issuer,
            settings.login_audience,
            PublishedKeys(settings.login_keys_url),
        ),
        login=LoginInfo(
            issuer=settings.login_issuer, audience=settings.login_audience
        ),
        login_page=LoginPage(
            address=settings.login_page_url,
            token_url=settings.login_token_url,
            client=settings.login_client,
            secret=None if secret is None else secret.read_text().strip(),
            public_url=settings.public_url,
        ),
        rate_limit=RateLimit(settings.requests_per_second),
    )
    app = api_app.create_app(services, largest_request=settings.largest_request)
    try:
        uvicorn.run(app, host=host, port=port, access_log=False)
    finally:
        exchange.database.close()


def work() -> None:
    """Run the worker until someone stops the process.

    It finishes its current steps first.
    """
    observability.write_logs_as_json()
    settings = WorkerSettings.load()
    observability.send_telemetry("transactor-worker", settings.telemetry_url)
    exchange = settings.exchange()
    catalog.check_installed(exchange)
    stop = threading.Event()

    def tell_to_stop(*_: object) -> None:
        stop.set()

    for kind in (signal.SIGTERM, signal.SIGINT):
        signal.signal(kind, tell_to_stop)
    try:
        worker = Worker(
            exchange,
            settings.adapters(),
            threads=settings.worker_threads,
            recovery_list=settings.lost_entries(),
        )
        worker.run(stop)
    finally:
        exchange.database.close()
