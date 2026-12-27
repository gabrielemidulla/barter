"""Remembers what was already done, so a repeated request does nothing twice."""

from collections.abc import Sequence

from sqlalchemy import Connection, delete, select, update
from sqlalchemy.dialects.postgresql import insert

from transactor.protocol.api import RequestId
from transactor.protocol.canonical import Digest
from transactor.server.problems import ProblemError
from transactor.server.storage.tables import requests


def claim(
    connection: Connection, sender: str, request: RequestId, body: Digest, result: str
) -> str:
    """Return `result`, or the result of the first request with this ID.

    If the first one is still running, this waits for it.
    """
    new = connection.execute(
        insert(requests)
        .values(sender=sender, request=request, body=body, result=result)
        .on_conflict_do_nothing()
    )
    if new.rowcount == 1:
        return result
    first = connection.execute(
        select(requests).where(requests.c.sender == sender, requests.c.request == request)
    ).one()
    if first.body is not None and first.body != body:
        raise ProblemError(
            409, "request-id-reused", "This request ID was already used for something else."
        )
    return first.result


def forget_body(connection: Connection, result: str) -> None:
    """Whoever guesses what was asked could check the guess with this hash."""
    connection.execute(update(requests).where(requests.c.result == result).values(body=None))


def forget(connection: Connection, results: Sequence[str]) -> None:
    connection.execute(delete(requests).where(requests.c.result.in_(results)))
