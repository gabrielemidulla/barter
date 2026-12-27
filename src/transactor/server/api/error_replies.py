"""Turns every failure into the same kind of answer."""

from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from psycopg.errors import LockNotAvailable, QueryCanceled, UniqueViolation
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.exc import TimeoutError as NoConnectionError
from starlette.exceptions import HTTPException
from starlette.responses import Response
import structlog

from transactor.protocol.api import ProblemReport
from transactor.server.errors import ProblemError

_log = structlog.stdlib.get_logger()


def problem_reply(report: ProblemReport) -> Response:
    """The HTTP answer for a problem, as problem+json."""
    return Response(
        report.model_dump_json(),
        status_code=report.status,
        media_type="application/problem+json",
        headers=(
            {"WWW-Authenticate": "Bearer"}
            if report.status == HTTPStatus.UNAUTHORIZED
            else None
        ),
    )


def _known(_: Request, error: Exception) -> Response:
    assert isinstance(error, ProblemError)  # noqa: S101
    return problem_reply(
        ProblemReport(
            status=error.status, title=error.title, problem=error.problem
        )
    )


def _not_valid(_: Request, error: Exception) -> Response:
    assert isinstance(error, RequestValidationError)  # noqa: S101
    first = error.errors()[0]
    where = ".".join(str(part) for part in first["loc"])
    title = f"The request is not valid at {where}: {first['msg']}"
    return problem_reply(
        ProblemReport(status=422, title=title[:500], problem="invalid")
    )


def _http(_: Request, error: Exception) -> Response:
    assert isinstance(error, HTTPException)  # noqa: S101
    code = "not-found" if error.status_code == 404 else "invalid"  # noqa: PLR2004
    return problem_reply(
        ProblemReport(
            status=error.status_code, title=str(error.detail), problem=code
        )
    )


def _database(_: Request, error: Exception) -> Response:
    cause = error.orig if isinstance(error, DBAPIError) else None
    if isinstance(error, IntegrityError) and isinstance(cause, UniqueViolation):
        title = "Something with this name, login or key exists already."
        return problem_reply(
            ProblemReport(status=409, title=title, problem="exists-already")
        )
    busy = isinstance(
        error, NoConnectionError | OperationalError
    ) or isinstance(cause, LockNotAvailable | QueryCanceled)
    if not busy:
        return _unexpected(_, error)
    _log.error("the database did not answer in time", exc_info=error)
    title = "The exchange is busy. Send the same request again in a moment."
    return problem_reply(ProblemReport(status=503, title=title, problem="busy"))


def _unexpected(_: Request, error: Exception) -> Response:
    _log.error(
        "a request failed because of a mistake in the server", exc_info=error
    )
    title = "Something went wrong in the exchange. Nothing was changed."
    return problem_reply(
        ProblemReport(status=500, title=title, problem="server-error")
    )


def add_replies(app: FastAPI) -> None:
    """Register a handler for every kind of failure."""
    app.add_exception_handler(ProblemError, _known)
    app.add_exception_handler(RequestValidationError, _not_valid)
    app.add_exception_handler(HTTPException, _http)
    app.add_exception_handler(DBAPIError, _database)
    app.add_exception_handler(NoConnectionError, _database)
    app.add_exception_handler(Exception, _unexpected)
