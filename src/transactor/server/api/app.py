"""Puts the API together."""

import time
from collections.abc import Awaitable, Callable

import structlog
from fastapi import FastAPI, Request
from opentelemetry import metrics, trace
from sqlalchemy import text
from starlette.responses import Response

from transactor.server.api import assets, catalog, confirm, messages, people, transactions
from transactor.server.api.callers import Services
from transactor.server.api.limits import SizeLimit
from transactor.server.api.replies import add_replies
from transactor.server.operations.catalog import check_installed

_log = structlog.stdlib.get_logger()


_tracer = trace.get_tracer("transactor")
_durations = metrics.get_meter("transactor").create_histogram(
    "transactor.requests", unit="s", description="How long requests take"
)


def _write_request(request: Request, response: Response, seconds: float) -> None:
    _log.info(
        "request",
        method=request.method,
        path=request.url.path,
        transaction=request.path_params.get("transaction"),
        status=response.status_code,
        milliseconds=round(seconds * 1000, 1),
    )


def create_app(services: Services, *, largest_request: int = 1_000_000) -> FastAPI:
    """Fails if a published template's code has changed."""
    check_installed(services.exchange)
    app = FastAPI(title="Transactor", description="Signed, all-or-nothing deals between agents")
    app.state.services = services
    add_replies(app)
    for part in (transactions, messages, catalog, people, assets, confirm):
        app.include_router(part.router)

    @app.get("/health", include_in_schema=False)
    def health() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        services.exchange.database.run(lambda connection: connection.execute(text("SELECT 1")))
        return {"status": "ok"}

    @app.middleware("http")
    async def write_log(  # pyright: ignore[reportUnusedFunction]
        request: Request, proceed: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path == "/health":
            return await proceed(request)
        started = time.perf_counter()
        with _tracer.start_as_current_span("request") as span:
            response = await proceed(request)
            # The pattern and not the address, which would be different for every deal.
            route = getattr(request.scope.get("route"), "path", "unknown")
            seconds = time.perf_counter() - started
            facts = {"method": request.method, "route": route, "status": response.status_code}
            span.update_name(f"{request.method} {route}")
            span.set_attributes(facts)
            _durations.record(seconds, facts)
            _write_request(request, response, seconds)
        return response

    app.add_middleware(SizeLimit, largest=largest_request)
    return app
