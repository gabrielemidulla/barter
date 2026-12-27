"""Puts the API together."""

from collections.abc import Awaitable, Callable, MutableMapping
import time
from typing import Any

from fastapi import FastAPI, Request
from opentelemetry import trace
from sqlalchemy import text
from starlette.responses import Response
import structlog

from transactor.server.api import error_replies
from transactor.server.api.dependencies import Services
from transactor.server.api.routes import (
    assets,
    catalog,
    confirm,
    messages,
    people,
    transactions,
)
from transactor.server.operations import catalog as operations_catalog

_log = structlog.stdlib.get_logger()
_tracer = trace.get_tracer("transactor")


def _is_health(scope: MutableMapping[str, Any]) -> bool:
    return scope["path"] == "/health"


def _write_request(request: Request, status: int, seconds: float) -> None:
    _log.info(
        "request",
        method=request.method,
        path=request.url.path,
        transaction=request.path_params.get("transaction"),
        status=status,
        milliseconds=round(seconds * 1000, 1),
    )


def create_app(
    services: Services, *, largest_request: int = 1_000_000
) -> FastAPI:
    """Fails if a published template's code has changed."""
    operations_catalog.check_installed(services.exchange)
    app = FastAPI(
        title="Transactor",
        description="Signed, all-or-nothing deals between agents",
        max_body_size=largest_request,
        # FastAPI measures every request. Its traces would contain whole
        # addresses, and the one that an owner's browser comes back to has a
        # login code in it.
        telemetry={"tracing": False, "exclude": _is_health},
    )
    app.state.services = services
    error_replies.add_replies(app)
    for part in (transactions, messages, catalog, people, assets, confirm):
        app.include_router(part.router)

    @app.get("/health", include_in_schema=False)
    def health() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        services.exchange.database.run(
            lambda connection: connection.execute(text("SELECT 1"))
        )
        return {"status": "ok"}

    @app.middleware("http")
    async def write_log(  # pyright: ignore[reportUnusedFunction]
        request: Request, proceed: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if _is_health(request.scope):
            return await proceed(request)
        started = time.perf_counter()
        with _tracer.start_as_current_span("request") as span:
            status = 500  # What the caller gets if something here fails.
            try:
                response = await proceed(request)
                status = response.status_code
            finally:
                # The pattern and not the address, which would be different for
                # every deal.
                route = getattr(request.scope.get("route"), "path", "unknown")
                span.update_name(f"{request.method} {route}")
                span.set_attribute("status", status)
                if transaction := request.path_params.get("transaction"):
                    span.set_attribute("transaction", transaction)
                _write_request(request, status, time.perf_counter() - started)
        return response

    return app
