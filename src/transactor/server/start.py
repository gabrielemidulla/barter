"""Starts the API and the worker with real settings."""

import signal
import threading

import uvicorn

from transactor.protocol.api import LoginInfo
from transactor.server.api.app import create_app
from transactor.server.api.callers import Services
from transactor.server.api.limits import RateLimit
from transactor.server.logging import write_logs_as_json
from transactor.server.logins import LoginPage, Logins, PublishedKeys
from transactor.server.operations.catalog import check_installed
from transactor.server.settings import ServerSettings, WorkerSettings
from transactor.server.telemetry import send_telemetry
from transactor.server.worker.loop import Worker


def serve(host: str, port: int) -> None:
    write_logs_as_json()
    settings = ServerSettings.load()
    send_telemetry("transactor-api", settings.telemetry_url)
    exchange = settings.exchange()
    secret = settings.login_client_secret_file
    services = Services(
        exchange=exchange,
        logins=Logins(
            settings.login_issuer, settings.login_audience, PublishedKeys(settings.login_keys_url)
        ),
        login=LoginInfo(issuer=settings.login_issuer, audience=settings.login_audience),
        login_page=LoginPage(
            address=settings.login_page_url,
            token_url=settings.login_token_url,
            client=settings.login_client,
            secret=None if secret is None else secret.read_text().strip(),
            public_url=settings.public_url,
        ),
        rate_limit=RateLimit(settings.requests_per_second),
    )
    app = create_app(services, largest_request=settings.largest_request)
    try:
        uvicorn.run(app, host=host, port=port, access_log=False)
    finally:
        exchange.database.close()


def work() -> None:
    """Run the worker until someone stops the process. It finishes its current steps first."""
    write_logs_as_json()
    settings = WorkerSettings.load()
    send_telemetry("transactor-worker", settings.telemetry_url)
    exchange = settings.exchange()
    check_installed(exchange)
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
