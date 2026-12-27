"""What the worker does next, given what an outside service answered.

The worker saves each step before sending it. After a crash, a step that was already sent
is looked up, never blindly repeated.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum

from transactor.core.deal import PlannedCall
from transactor.core.decisions import Decision, Problem, Refused
from transactor.core.ledger import Release
from transactor.core.states import (
    Committed,
    Committing,
    Direction,
    RolledBack,
    StepResult,
    Stuck,
)
from transactor.core.transitions import transfers
from transactor.protocol.canonical import Digest, digest
from transactor.protocol.envelope import Envelope

_LONGEST_TEXT = 500


def is_reference(text: str) -> bool:
    """People read it on a screen and services get it back, so only plain text will do."""
    return 0 < len(text.strip()) <= len(text) <= _LONGEST_TEXT and text.isprintable()


def as_reason(text: str) -> str | None:
    """Made to fit instead of refused, because the answer that it explains counts either way."""
    words = "".join(each if each.isprintable() else " " for each in text).split()
    return " ".join(words)[:_LONGEST_TEXT] or None


@dataclass(frozen=True, slots=True)
class Done:
    reference: str | None = None


@dataclass(frozen=True, slots=True)
class Failed:
    """The service is certain that it did not and will not happen."""

    reason: str | None = None
    """In the words of the service. Every party can read it."""


@dataclass(frozen=True, slots=True)
class Pending:
    """The service is still working on it."""


@dataclass(frozen=True, slots=True)
class Unknown:
    """No answer, or one that does not say what happened."""


@dataclass(frozen=True, slots=True)
class NotFound:
    """The service was asked, and has never seen the call. It could still arrive."""


type Answer = Done | Failed | Pending | Unknown | NotFound


class Next(Enum):
    """What the worker does when the deal's state does not change."""

    LOOK_UP = "look-up"
    SEND_AGAIN = "send-again"


@dataclass(frozen=True, slots=True)
class Service:
    """What an outside service is able to do."""

    can_look_up: bool
    recognises_repeats: bool
    longest_call: timedelta
    """After this long, a call that is still open is cut off."""


@dataclass(frozen=True, slots=True)
class Step:
    call: int
    undo: bool

    def __str__(self) -> str:
        """How an operator names it, such as `2` or `1-undo`."""
        return f"{self.call + 1}-undo" if self.undo else str(self.call + 1)


type Progress = Decision[Committing | Stuck | Committed | RolledBack]


def current_step(state: Committing | Stuck) -> Step:
    """The call, or undo, that has no result yet."""
    if state.direction is Direction.FORWARD:
        return Step(len(state.results), undo=False)
    return Step(_to_undo(state.results)[0], undo=True)


def planned_call(state: Committing | Stuck) -> PlannedCall:
    return state.deal.plan.calls[current_step(state).call]


def repeat_key(envelope: Envelope, step: Step) -> Digest:
    """Lets a service recognise the same call sent twice. It survives a restore."""
    return digest(
        "transactor.repeat-key.v1",
        {
            "exchange": envelope.exchange,
            "transaction": envelope.transaction,
            "call": step.call,
            "undo": step.undo,
        },
    )


def start_step(state: Committing, now: datetime) -> Decision[Committing] | Next:
    """Called before sending. If the step was already sent, look it up instead."""
    if state.started_at is not None:
        return Next.LOOK_UP
    return Decision(replace(state, started_at=now))


def after_answer(
    state: Committing, answer: Answer, service: Service, now: datetime
) -> Progress | Next:
    if state.started_at is None:
        raise ValueError("a step must be saved as started before it is sent")
    limit = timedelta(seconds=planned_call(state).wait_at_most_seconds)
    in_time = now < state.started_at + limit
    settle_from = now + service.longest_call
    stuck = Decision(
        Stuck(state.deal, state.signatures, state.direction, state.results, settle_from)
    )

    match answer:
        case Done(reference=reference):
            return _finish_step(state, now, done=True, reference=reference)
        case Failed(reason=reason):
            if state.direction is Direction.UNDOING:
                return stuck
            return _finish_step(state, now, done=False, reason=reason)
        case Pending() | Unknown():
            return Next.LOOK_UP if in_time and service.can_look_up else stuck
        case NotFound():
            return Next.SEND_AGAIN if in_time and service.recognises_repeats else stuck


def ask_again(state: Stuck, now: datetime) -> Decision[Committing]:
    """The service works again, so it may know by now. The step gets a new waiting time.

    It counts as sent, so the worker looks it up before anything else.
    """
    return Decision(
        Committing(state.deal, state.signatures, state.direction, state.results, started_at=now),
        start_worker=True,
    )


def settle(
    state: Stuck,
    *,
    done: bool,
    now: datetime,
    reference: str | None = None,
    reason: str | None = None,
) -> Progress | Refused:
    """An operator found out what happened to the one step nobody could explain.

    A later refund needs the reference, such as the payment ID.
    """
    if now < state.settle_from:
        return Refused(Problem.TOO_EARLY)
    if state.direction is Direction.UNDOING and not done:
        return Refused(Problem.NOT_ALLOWED)
    return _finish_step(state, now, done=done, reference=reference, reason=reason, by_operator=True)


def _finish_step(
    state: Committing | Stuck,
    now: datetime,
    *,
    done: bool,
    reference: str | None = None,
    reason: str | None = None,
    by_operator: bool = False,
) -> Progress:
    step = current_step(state)
    result = StepResult(
        call=step.call,
        undo=step.undo,
        done=done,
        reference=reference,
        reason=reason,
        by_operator=by_operator,
    )
    results = (*state.results, result)
    deal, signatures = state.deal, state.signatures

    direction = state.direction if done else Direction.UNDOING
    if direction is Direction.FORWARD and len(results) == len(deal.plan.calls):
        return Decision(Committed(deal, signatures, results, now), ledger=transfers(deal))
    if direction is Direction.UNDOING and not _to_undo(results):
        releases = tuple(Release(h.asset, h.source, h.quantity) for h in deal.plan.holds)
        return Decision(RolledBack(deal, signatures, results, now), ledger=releases)
    return Decision(Committing(deal, signatures, direction, results), start_worker=True)


def _to_undo(results: tuple[StepResult, ...]) -> list[int]:
    """Calls that happened and are not undone yet, latest first."""
    undone = {result.call for result in results if result.undo}
    happened = [result.call for result in results if result.done and not result.undo]
    return [call for call in reversed(happened) if call not in undone]
