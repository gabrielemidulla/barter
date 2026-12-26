"""Puts the API together."""

import time
from collections.abc import Awaitable, Callable

import structlog
from fastapi import FastAPI, Request
from sqlalchemy import text
from starlette.responses import Response

from transactor.server.api import assets, catalog, confirm, people, transactions
from transactor.server.api.callers import Services
from transactor.server.api.limits import SizeLimit
from transactor.server.api.replies import add_replies
from transactor.server.operations.catalog import check_installed

_log = structlog.stdlib.get_logger()


def create_app(services: Services, *, largest_request: int = 1_000_000) -> FastAPI:
    """Fails if a published template's code has changed."""
    check_installed(services.exchange)
    app = FastAPI(title="Transactor", description="Signed, all-or-nothing deals between agents")
    app.state.services = services
    add_replies(app)
    for part in (transactions, catalog, people, assets, confirm):
        app.include_router(part.router)

    @app.get("/health", include_in_schema=False)
    def health() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        services.exchange.database.run(lambda connection: connection.execute(text("SELECT 1")))
        return {"status": "ok"}

    @app.middleware("http")
    async def write_log(  # pyright: ignore[reportUnusedFunction]
        request: Request, proceed: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        started = time.perf_counter()
        response = await proceed(request)
        if request.url.path == "/health":
            return response
        _log.info(
            "request",
            method=request.method,
            path=request.url.path,
            transaction=request.path_params.get("transaction"),
            status=response.status_code,
            milliseconds=round((time.perf_counter() - started) * 1000, 1),
        )
        return response

    app.add_middleware(SizeLimit, largest=largest_request)
    return app
