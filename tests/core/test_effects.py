from dataclasses import replace
from datetime import timedelta

import pytest

from tests import helpers
from tests.helpers import (
    LONGEST_CALL,
    NOW,
    SALT,
    SERVICE,
    Agent,
    Exchange,
    PurchaseOrder,
)
from transactor.core import effects as fx
from transactor.core import receipts
from transactor.core.decisions import Decision, Problem, Refused
from transactor.core.states import (
    Committed,
    Committing,
    Direction,
    RolledBack,
    StepResult,
    Stuck,
)
from transactor.protocol.canonical import Digest
from transactor.simulation.template_check import memory_exchange

FULL = SERVICE
LATER = NOW + LONGEST_CALL
NO_LOOKUP = fx.Service(
    can_look_up=False, recognises_repeats=True, longest_call=LONGEST_CALL
)
NO_REPEATS = fx.Service(
    can_look_up=True, recognises_repeats=False, longest_call=LONGEST_CALL
)


@pytest.fixture
def started(exchange: Exchange, atlas: Agent, nova: Agent) -> Committing:
    """An order whose charge has just been sent."""
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    exchange.agree(deal, atlas, nova)
    return _start(memory_exchange.ok(exchange.commit(deal, atlas)))


def _start(state: object) -> Committing:
    assert isinstance(state, Committing)
    result = fx.start_step(state, NOW)
    assert isinstance(result, Decision)
    return result.state


def _after(state: Committing, answer: fx.Answer) -> object:
    result = fx.after_answer(state, answer, FULL, NOW)
    assert isinstance(result, Decision)
    return result.state


def test_a_step_that_was_sent_is_looked_up_after_a_crash(
    started: Committing,
) -> None:
    assert fx.start_step(started, NOW) is fx.Next.LOOK_UP


@pytest.mark.parametrize(
    ("answer", "service", "minutes", "expected"),
    [
        (fx.Pending(), FULL, 59, fx.Next.LOOK_UP),
        (fx.Pending(), FULL, 60, Stuck),
        (fx.Unknown(), FULL, 0, fx.Next.LOOK_UP),
        (fx.Unknown(), FULL, 60, Stuck),
        (fx.Unknown(), NO_LOOKUP, 0, Stuck),
        (fx.NotFound(), FULL, 0, fx.Next.SEND_AGAIN),
        (fx.NotFound(), NO_REPEATS, 0, Stuck),
        (fx.NotFound(), FULL, 60, Stuck),
    ],
)
def test_what_the_worker_does_next(
    started: Committing,
    answer: fx.Answer,
    service: fx.Service,
    minutes: int,
    expected: fx.Next | type[Stuck],
) -> None:
    result = fx.after_answer(
        started, answer, service, NOW + timedelta(minutes=minutes)
    )
    if isinstance(expected, fx.Next):
        assert result is expected
    else:
        assert isinstance(result, Decision)
        assert isinstance(result.state, expected)
        assert result.ledger == ()


def test_a_failed_shipment_refunds_the_charge(started: Committing) -> None:
    shipping = _start(_after(started, fx.Done("pay_1")))
    undoing = _after(shipping, fx.Failed("out of boxes"))
    assert isinstance(undoing, Committing)
    assert undoing.direction is Direction.UNDOING
    assert undoing.results[-1].reason == "out of boxes"
    assert undoing.started_at is None
    assert fx.current_step(undoing) == fx.Step(call=0, undo=True)
    assert fx.repeat_key(
        undoing.deal.envelope, fx.current_step(undoing)
    ) != fx.repeat_key(started.deal.envelope, fx.current_step(started))
    assert isinstance(_after(_start(undoing), fx.Done("ref_1")), RolledBack)


def test_a_failed_undo_is_stuck_and_can_only_be_settled_as_done(
    started: Committing,
) -> None:
    undoing = _start(_after(_start(_after(started, fx.Done())), fx.Failed()))
    stuck = _after(undoing, fx.Failed())
    assert isinstance(stuck, Stuck)
    assert fx.settle(stuck, done=False, now=LATER) == Refused(
        Problem.NOT_ALLOWED
    )
    result = fx.settle(stuck, done=True, now=LATER)
    assert isinstance(result, Decision)
    assert isinstance(result.state, RolledBack)


def test_an_operator_settles_the_effect_and_the_worker_continues(
    started: Committing,
) -> None:
    stuck = Stuck(
        started.deal,
        started.signatures,
        started.direction,
        started.results,
        LATER,
    )
    result = fx.settle(stuck, done=True, now=LATER)
    assert isinstance(result, Decision)
    done = _after(_start(result.state), fx.Done())
    assert isinstance(done, Committed)
    receipt = receipts.receipt_for(
        done, previous_entry=Digest("0" * 64), results_salt=SALT
    )
    assert [(r.effect, r.done) for r in receipt.operator_results] == [(0, True)]


def test_the_repeat_key_does_not_depend_on_when_the_step_was_sent(
    started: Committing,
) -> None:
    assert fx.repeat_key(
        started.deal.envelope,
        fx.current_step(replace(started, started_at=None)),
    ) == fx.repeat_key(started.deal.envelope, fx.current_step(started))


def test_an_operator_waits_until_no_call_can_be_on_its_way(
    started: Committing,
) -> None:
    result = fx.after_answer(started, fx.Unknown(), NO_LOOKUP, NOW)
    assert isinstance(result, Decision)
    assert isinstance(result.state, Stuck)
    too_early = LATER - timedelta(seconds=1)
    assert fx.settle(result.state, done=False, now=too_early) == Refused(
        Problem.TOO_EARLY
    )
    assert isinstance(fx.settle(result.state, done=False, now=LATER), Decision)


def test_an_operator_can_record_the_payment_reference(
    started: Committing,
) -> None:
    stuck = Stuck(
        started.deal,
        started.signatures,
        started.direction,
        started.results,
        NOW,
    )
    result = fx.settle(stuck, done=True, now=NOW, reference="pay_1")
    assert isinstance(result, Decision)
    assert isinstance(result.state, Committing)
    assert result.state.results[0].reference == "pay_1"


def test_a_result_without_a_reason_has_the_same_hash_as_before_there_were_reasons() -> (  # noqa: E501 - long name
    None
):
    result = StepResult(call=0, undo=False, done=True, reference="pay_1")
    assert result.model_dump(mode="json") == {
        "call": 0,
        "undo": False,
        "done": True,
        "reference": "pay_1",
        "by_operator": False,
    }
