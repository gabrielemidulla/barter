"""Pretend payments and fulfilment.

They can be told to fail, stay silent or take their time.
"""

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
import threading
from typing import Annotated, override

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, JsonValue

from transactor.core.effects import (
    Answer,
    Done,
    Failed,
    NotFound,
    Pending,
    Service,
    Unknown,
)
from transactor.core.states import Committing, Direction, Stuck
from transactor.protocol.canonical import Digest
from transactor.protocol.ids import Name, ServiceName
from transactor.server.worker.adapters import Adapter, OutsideCall, Reply, Undo


class Fault(StrEnum):
    """What goes wrong with the next call.

    Attributes:
        LOSE_CALL: The call never arrives.
        LOSE_ANSWER: The call is carried out, but the answer never arrives.
        TAKE_TIME: It is still pending the first two times someone asks.
    """

    FAIL = "fail"
    LOSE_CALL = "lose-call"
    LOSE_ANSWER = "lose-answer"
    TAKE_TIME = "take-time"


@dataclass
class _Known:
    call: OutsideCall
    answer: Done | Failed
    looks_until_ready: int = 0

    def now(self) -> Answer:
        return self.answer if self.looks_until_ready == 0 else Pending()


@dataclass
class FakeService(Adapter):
    """Remembers every call by its key.

    A real service with repeat keys does the same.

    Attributes:
        faults: One for each of the next calls. None means that nothing goes
            wrong.
        chance: Asked once `faults` is empty.
        why: What it says when it fails.
        happened: Everything it really carried out, in order. Nothing may be in
            here twice.
    """

    name: str
    abilities: Service = field(
        default_factory=lambda: Service(
            can_look_up=True,
            recognises_repeats=True,
            longest_call=timedelta(seconds=5),
        )
    )
    faults: deque[Fault | None] = field(default_factory=deque[Fault | None])
    chance: Callable[[], Fault | None] = lambda: None
    gives_references: bool = True
    why: str | None = "refused, as a test asked for"
    happened: list[OutsideCall] = field(default_factory=list[OutsideCall])
    _known: dict[Digest, _Known] = field(default_factory=dict[Digest, _Known])
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    @override
    def service(self) -> Service:
        return self.abilities

    @override
    def send(self, call: OutsideCall) -> Answer:
        with self._lock:
            fault = self.faults.popleft() if self.faults else self.chance()
            if fault is Fault.LOSE_CALL:
                return Unknown()
            known = self._known.get(call.key)
            if known is None or not self.abilities.recognises_repeats:
                known = self._known[call.key] = self._carry_out(call, fault)
            return Unknown() if fault is Fault.LOSE_ANSWER else known.now()

    @override
    def look_up(self, call: OutsideCall) -> Answer:
        with self._lock:
            known = self._known.get(call.key)
            if known is None:
                return NotFound()
            answer = known.now()
            known.looks_until_ready = max(0, known.looks_until_ready - 1)
            return answer

    def do_by_hand(self, call: OutsideCall) -> None:
        """Someone calls the service and gets it done.

        This works although it had refused.
        """
        with self._lock:
            self._known[call.key] = self._carry_out(call, None)

    def _carry_out(self, call: OutsideCall, fault: Fault | None) -> _Known:
        undoes_nothing = (
            call.undo is not None and call.undo.key not in self._known
        )
        if undoes_nothing:
            return _Known(call, Failed("there is nothing to undo"))
        if fault is Fault.FAIL:
            return _Known(call, Failed(self.why))
        self.happened.append(call)
        reference = (
            f"{self.name}_{len(self.happened)}"
            if self.gives_references
            else None
        )
        return _Known(
            call, Done(reference), 2 if fault is Fault.TAKE_TIME else 0
        )


def find_out(service: FakeService, state: Stuck) -> Done | Failed | None:
    """What an operator does about a stuck step.

    None if the service is still working on it.

    A step that cannot be undone in the usual way is undone by hand.
    """
    step = Committing(
        state.deal, state.signatures, state.direction, state.results
    )
    call = OutsideCall.for_step(step)
    match service.look_up(call):
        case Done() as answer:
            return answer
        case Pending():
            return None
        case _ if state.direction is Direction.FORWARD:
            return Failed()
        case _:
            service.do_by_hand(call)
            return Done()


class UndoBody(BaseModel):
    """Which earlier call to take back."""

    key: Digest
    reference: str | None


class CallBody(BaseModel):
    """What is sent to carry out one call."""

    operation: Name
    request: dict[str, JsonValue]
    undo: UndoBody | None = None


class FaultsBody(BaseModel):
    """What should go wrong with the next calls."""

    faults: list[Fault]


def create_app(services: Mapping[ServiceName, FakeService]) -> FastAPI:
    """The same services over HTTP, as a real one would offer them."""
    app = FastAPI(title="Fake services", description="For development only")

    def find(name: ServiceName) -> FakeService:
        if name not in services:
            raise HTTPException(404)
        return services[name]

    @app.post("/{name}/calls")
    def send(  # pyright: ignore[reportUnusedFunction]
        name: ServiceName,
        body: CallBody,
        idempotency_key: Annotated[Digest, Header()],
    ) -> Reply:
        undo = (
            None
            if body.undo is None
            else Undo(body.undo.key, body.undo.reference)
        )
        call = OutsideCall(idempotency_key, body.operation, body.request, undo)
        return _reply(find(name).send(call))

    @app.get("/{name}/calls/{key}")
    def look_up(name: ServiceName, key: Digest) -> Reply:  # pyright: ignore[reportUnusedFunction]
        return _reply(find(name).look_up(OutsideCall(key, Name("look-up"), {})))

    @app.get("/{name}/happened")
    def happened(name: ServiceName) -> int:
        """How many calls were carried out. For tests."""
        return len(find(name).happened)

    @app.post("/{name}/faults", status_code=204)
    def add_faults(name: ServiceName, body: FaultsBody) -> None:  # pyright: ignore[reportUnusedFunction]
        """What goes wrong with the next calls, one fault for each."""
        find(name).faults.extend(body.faults)

    return app


def _reply(answer: Answer) -> Reply:
    match answer:
        case Done(reference=reference):
            return Reply(status="done", reference=reference)
        case Failed(reason=reason):
            return Reply(status="failed", reason=reason)
        case Pending():
            return Reply(status="pending")
        case NotFound():
            return Reply(status="not-found")
        case Unknown():
            raise HTTPException(500, "The answer was lost on purpose.")
