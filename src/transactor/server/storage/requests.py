"""Remembers what was already done, so a repeated request does nothing twice."""

from sqlalchemy import Connection, select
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
    if first.body != body:
        raise ProblemError(
            409, "request-id-reused", "This request ID was already used for something else."
        )
    return first.result
