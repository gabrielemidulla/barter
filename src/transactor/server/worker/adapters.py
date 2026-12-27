"""How the worker talks to outside services.

Every service does two things: carry out a call, and say what became of one. An
undo is a call like any other, which names the call it takes back.
"""

import asyncio
from dataclasses import dataclass
from http import HTTPStatus
from typing import Literal, Protocol

import httpx2
from pydantic import BaseModel, JsonValue, ValidationError, field_validator
import structlog

from transactor.core import effects
from transactor.core.effects import (
    Answer,
    Done,
    Failed,
    NotFound,
    Pending,
    Service,
    Step,
    Unknown,
)
from transactor.core.states import Committing
from transactor.protocol.canonical import Digest
from transactor.protocol.ids import Name

_LARGEST_ANSWER = 100_000
_log = structlog.stdlib.get_logger()


@dataclass(frozen=True, slots=True)
class Undo:
    """The earlier call to take back."""

    key: Digest
    reference: str | None


@dataclass(frozen=True, slots=True)
class OutsideCall:
    """One call to an outside service.

    Attributes:
        key: The same call always has the same key, however often it is sent.
        undo: Set if this call takes back an earlier one.
    """

    key: Digest
    operation: Name
    request: dict[str, JsonValue]
    undo: Undo | None = None

    @classmethod
    def for_step(cls, state: Committing) -> "OutsideCall":
        """The call for the deal's current step, or its undo."""
        envelope, step, planned = (
            state.deal.envelope,
            effects.current_step(state),
            effects.planned_call(state),
        )
        undo = None
        if step.undo:
            first = next(
                r for r in state.results if r.call == step.call and not r.undo
            )
            key = effects.repeat_key(envelope, Step(step.call, undo=False))
            undo = Undo(key=key, reference=first.reference)
        return cls(
            key=effects.repeat_key(envelope, step),
            operation=planned.operation,
            request=planned.request,
            undo=undo,
        )


class Adapter(Protocol):
    """How the worker reaches one outside service."""

    @property
    def service(self) -> Service:
        """What the service is able to do."""
        ...

    def send(self, call: OutsideCall) -> Answer:
        """Carry it out. Must return within the service's `longest_call`."""
        ...

    def look_up(self, call: OutsideCall) -> Answer:
        """Say what became of a call, without changing anything."""
        ...


class Reply(BaseModel):
    """What a service answers over HTTP. Other fields are ignored.

    Attributes:
        reference: The service's own name for what it did.
        reason: Why it failed. Every party of the deal can read it.
    """

    status: Literal["done", "failed", "pending", "not-found"]
    reference: str | None = None
    reason: str | None = None

    @field_validator("reference")
    @classmethod
    def _plain(cls, value: str | None) -> str | None:
        if value is not None and not effects.is_reference(value):
            raise ValueError("not a usable reference")
        return value


class HttpAdapter:
    """Talks to a service over our small HTTP protocol.

    The service speaks it itself, or a program in front of it does.
    `POST {address}/calls` carries out a call, and `GET {address}/calls/{key}`
    looks it up. Only a clear answer counts. Anything else means that we do not
    know what happened.
    """

    def __init__(
        self, address: str, service: Service, token: str | None = None
    ) -> None:
        self.service = service
        self._address = address.rstrip("/")
        # A compressed answer could unpack to far more than we want to read.
        self._headers = {"Accept-Encoding": "identity"}
        if token is not None:
            if not token.isascii() or not token.isprintable() or " " in token:
                raise ValueError(
                    "the token of a service must be one line of plain text"
                )
            self._headers["Authorization"] = f"Bearer {token}"

    def send(self, call: OutsideCall) -> Answer:
        """Carry out the call. `Unknown` if no clear answer came."""
        undo: JsonValue = None
        if call.undo is not None:
            undo = {"key": call.undo.key, "reference": call.undo.reference}
        body: JsonValue = {
            "operation": call.operation,
            "request": call.request,
            "undo": undo,
        }
        answer = self._ask(
            "POST", "/calls", {"Idempotency-Key": call.key}, body
        )
        return Unknown() if isinstance(answer, NotFound) else answer

    def look_up(self, call: OutsideCall) -> Answer:
        """Ask what became of the call. Changes nothing."""
        return self._ask("GET", f"/calls/{call.key}", {}, None)

    def _ask(
        self, method: str, path: str, headers: dict[str, str], body: JsonValue
    ) -> Answer:
        try:
            status, content = asyncio.run(
                self._request(method, path, headers, body)
            )
        except (
            httpx2.HTTPError,
            httpx2.InvalidURL,
            TimeoutError,
            ValueError,
        ) as error:
            _log.warning(
                "no answer from a service", problem=type(error).__name__
            )
            return Unknown()
        try:
            reply = Reply.model_validate_json(content)
        except ValidationError:
            _log.warning("a service gave an unclear answer", status=status)
            return Unknown()
        if reply.status == "not-found":
            return NotFound()
        if status != HTTPStatus.OK:
            _log.warning("a service gave an unclear answer", status=status)
            return Unknown()
        match reply.status:
            case "done":
                return Done(reply.reference)
            case "failed":
                return Failed(
                    None
                    if reply.reason is None
                    else effects.as_reason(reply.reason)
                )
            case "pending":
                return Pending()

    async def _request(
        self, method: str, path: str, headers: dict[str, str], body: JsonValue
    ) -> tuple[int, bytes]:
        """One HTTP request. Returns the status and the body.

        Async only because that can limit the whole call, however slowly it
        trickles in.

        Raises:
            TimeoutError: It took longer than `longest_call`.
            ValueError: The answer is too long.
        """
        async with (
            asyncio.timeout(self.service.longest_call.total_seconds()),
            httpx2.AsyncClient(timeout=None, headers=self._headers) as client,
            client.stream(
                method, self._address + path, headers=headers, json=body
            ) as response,
        ):
            content = b""
            async for part in response.aiter_raw():
                content += part
                if len(content) > _LARGEST_ANSWER:
                    raise ValueError("the answer is too long")
            return response.status_code, content
