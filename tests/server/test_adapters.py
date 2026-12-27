"""Only a clear answer from a service counts.

Everything else means that we do not know.
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
import gzip
import time

from fastapi import FastAPI, Request
import pytest
from starlette.responses import RedirectResponse, Response, StreamingResponse

from tests.server.helpers import PAYMENTS, Running
from transactor.core.effects import (
    Answer,
    Done,
    Failed,
    NotFound,
    Pending,
    Service,
    Unknown,
)
from transactor.protocol.canonical import Digest
from transactor.protocol.ids import Name
from transactor.server.worker.adapters import HttpAdapter, OutsideCall, Undo
from transactor.simulation import fake_services
from transactor.simulation.fake_services import FakeService, Fault

SERVICE = Service(
    can_look_up=True, recognises_repeats=True, longest_call=timedelta(seconds=1)
)
FIRST, SECOND = Digest("1" * 64), Digest("2" * 64)
CHARGE = OutsideCall(FIRST, Name("charge"), {"amount": "5"})


@pytest.fixture
def payments() -> FakeService:
    return FakeService("payments")


@pytest.fixture
def adapter(payments: FakeService) -> Iterator[HttpAdapter]:
    with Running(fake_services.create_app({PAYMENTS: payments})) as server:
        yield HttpAdapter(f"{server.url}/payments", SERVICE)


def test_a_call_and_its_undo(
    payments: FakeService, adapter: HttpAdapter
) -> None:
    assert adapter.look_up(CHARGE) == NotFound()
    assert adapter.send(CHARGE) == Done("payments_1")
    assert adapter.send(CHARGE) == Done("payments_1")
    undo = OutsideCall(
        SECOND, Name("charge"), {"amount": "5"}, Undo(FIRST, "payments_1")
    )
    assert adapter.send(undo) == Done("payments_2")
    assert payments.happened == [CHARGE, undo]


@pytest.mark.parametrize(
    ("fault", "sent", "looked_up"),
    [
        (Fault.FAIL, Failed("no such card"), Failed("no such card")),
        (Fault.LOSE_CALL, Unknown(), NotFound()),
        (Fault.LOSE_ANSWER, Unknown(), Done("payments_1")),
        (Fault.TAKE_TIME, Pending(), Pending()),
    ],
)
def test_each_answer(
    payments: FakeService,
    adapter: HttpAdapter,
    fault: Fault,
    sent: Answer,
    looked_up: Answer,
) -> None:
    payments.why = "no such card"
    payments.faults.append(fault)
    assert adapter.send(CHARGE) == sent
    assert adapter.look_up(CHARGE) == looked_up


@pytest.mark.parametrize(
    ("said", "kept"),
    [
        (None, None),
        (" \n", None),
        ("two\nlines\x1b", "two lines"),
        ("x" * 9000, "x" * 500),
    ],
)
def test_a_strange_reason_never_hides_a_clear_answer(
    payments: FakeService,
    adapter: HttpAdapter,
    said: str | None,
    kept: str | None,
) -> None:
    payments.why = said
    payments.faults.append(Fault.FAIL)
    assert adapter.send(CHARGE) == Failed(kept)


def test_a_service_that_is_not_there() -> None:
    adapter = HttpAdapter("http://127.0.0.1:9", SERVICE)
    assert adapter.send(CHARGE) == Unknown()
    assert adapter.look_up(CHARGE) == Unknown()


async def _trickle() -> AsyncIterator[bytes]:
    for _ in range(100):
        yield b" "
        await asyncio.sleep(0.1)


async def _endless() -> AsyncIterator[bytes]:
    while True:
        yield b" " * 10_000
        await asyncio.sleep(
            0
        )  # Lets the server notice that nobody is listening.


def odd_services() -> FastAPI:
    app = FastAPI()
    seen: list[str | None] = []

    @app.api_route("/{kind}/{path:path}", methods=["GET", "POST"])
    async def answer(  # noqa: PLR0911
        kind: str, request: Request
    ) -> Response:  # pyright: ignore[reportUnusedFunction]
        seen.append(request.headers.get("Authorization"))
        match kind:
            case "error":
                return Response('{"status": "failed"}', 500)
            case "refusal":
                return Response('{"status": "done"}', 400)
            case "missing-page":
                return Response("<h1>Not Found</h1>", 404)
            case "odd":
                return Response('{"status": "perhaps"}')
            case "long-reference":
                return Response(
                    '{"status": "done", "reference": "' + "x" * 501 + '"}'
                )
            case "empty-reference":
                return Response('{"status": "done", "reference": ""}')
            case "fake-lines":
                return Response(
                    '{"status": "done", "reference": "a\\nstep 2: done"}'
                )
            case "compressed":
                small = gzip.compress(b'{"status": "done"}')
                return Response(small, headers={"Content-Encoding": "gzip"})
            case "elsewhere":
                return RedirectResponse("/secret/calls", 307)
            case "trickle":
                return StreamingResponse(_trickle())
            case "endless":
                return StreamingResponse(_endless())
            case _:
                return Response(
                    '{"status": "done", "reference": "' + str(seen[-1]) + '"}'
                )

    return app


@pytest.fixture(scope="module")
def odd() -> Iterator[str]:
    with Running(odd_services()) as server:
        yield server.url


@pytest.mark.parametrize(
    "kind",
    [
        "error",
        "refusal",
        "missing-page",
        "odd",
        "long-reference",
        "empty-reference",
        "fake-lines",
        "compressed",
        "elsewhere",
        "trickle",
        "endless",
    ],
)
def test_anything_unclear_is_unknown(odd: str, kind: str) -> None:
    adapter = HttpAdapter(f"{odd}/{kind}", SERVICE)
    started = time.monotonic()
    assert adapter.send(CHARGE) == Unknown()
    assert adapter.look_up(CHARGE) == Unknown()
    # Even an answer that trickles in is cut off in time.
    assert time.monotonic() - started < 4


def test_the_token_is_sent(odd: str) -> None:
    assert HttpAdapter(f"{odd}/secret/", SERVICE, "abc").send(CHARGE) == Done(
        "Bearer abc"
    )


def test_a_token_that_cannot_be_sent_is_noticed_at_once() -> None:
    with pytest.raises(ValueError, match="token"):
        HttpAdapter("http://service.test", SERVICE, "two\nlines")
