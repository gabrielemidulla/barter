"""Protects the server from requests that are too large or too many."""

import time
from collections import OrderedDict
from threading import Lock

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from transactor.protocol.api import ProblemReport
from transactor.server.api.replies import problem_reply

_REMEMBERED = 100_000


class RateLimit:
    """Each login can send `per_second` requests on average, and five seconds' worth at once.

    Every copy of the API counts for itself, so the real limit grows with the copies.
    """

    def __init__(self, per_second: int) -> None:
        self._per_second = per_second
        self._most = per_second * 5.0
        self._left: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self._lock = Lock()

    def allows(self, login: str) -> bool:
        now = time.monotonic()
        with self._lock:
            left, since = self._left.pop(login, (self._most, now))
            left = min(self._most, left + (now - since) * self._per_second)
            allowed = left >= 1
            self._left[login] = (left - 1 if allowed else left, now)
            if len(self._left) > _REMEMBERED:
                self._left.popitem(last=False)
        return allowed


class SizeLimit:
    """Reads the whole body before the request starts, and refuses one that is too long."""

    def __init__(self, app: ASGIApp, largest: int) -> None:
        self._app = app
        self._largest = largest

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        body = bytearray()
        size, more = 0, True
        # Clients read the answer only after sending everything, so let them finish within reason.
        while more and size <= self._largest * 10:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            part = message.get("body", b"")
            size += len(part)
            if size <= self._largest:
                body += part
            more = message.get("more_body", False)
        if size > self._largest:
            report = ProblemReport(
                status=413, title="The request is too large.", problem="too-large"
            )
            reply = problem_reply(report)
            # Hang up, or a client could keep us reading forever.
            reply.headers["Connection"] = "close"
            await reply(scope, receive, send)
            return

        whole: Message | None = {"type": "http.request", "body": bytes(body), "more_body": False}

        async def replay() -> Message:
            nonlocal whole
            if whole is None:
                return await receive()
            message, whole = whole, None
            return message

        await self._app(scope, replay, send)
