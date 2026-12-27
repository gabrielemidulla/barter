"""What the worker does next, given what an outside service answered.

The worker saves each step before sending it. After a crash, a step that was
already sent is looked up, never blindly repeated.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum

from transactor.core import transitions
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
from transactor.protocol import canonical
from transactor.protocol.canonical import Digest
from transactor.protocol.envelope import Envelope

_LONGEST_TEXT = 500


def is_reference(text: str) -> bool:
    """Whether a service's reference is safe to keep.

    People read it on a screen and services get it back, so only plain text will
    do.
    """
    return (
        0 < len(text.strip()) <= len(text) <= _LONGEST_TEXT
        and text.isprintable()
    )


def as_reason(text: str) -> str | None:
    """Clean up a service's reason for a failure.

    It is made to fit instead of refused, because the answer that it explains
    counts either way.

    Returns:
        One line of printable text, cut to a limit, or None if nothing is left.
    """
    words = "".join(
        each if each.isprintable() else " " for each in text
    ).split()
    return " ".join(words)[:_LONGEST_TEXT] or None


@dataclass(frozen=True, slots=True)
class Done:
    """The call happened.

    Attributes:
        reference: What the service calls it, such as a payment ID.
    """

    reference: str | None = None


@dataclass(frozen=True, slots=True)
class Failed:
    """The service is certain that it did not and will not happen.

    Attributes:
        reason: In the words of the service. Every party can read it.
    """

    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Pending:
    """The service is still working on it."""


@dataclass(frozen=True, slots=True)
class Unknown:
    """No answer, or one that does not say what happened."""


@dataclass(frozen=True, slots=True)
class NotFound:
    """The service was asked, and has never seen the call.

    It could still arrive.
    """


type Answer = Done | Failed | Pending | Unknown | NotFound


class Next(Enum):
    """What the worker does when the deal's state does not change."""

    LOOK_UP = "look-up"
    SEND_AGAIN = "send-again"


@dataclass(frozen=True, slots=True)
class Service:
    """What an outside service is able to do.

    Attributes:
        can_look_up: It can say what happened to an earlier call.
        recognises_repeats: The same call sent twice happens only once.
        longest_call: After this long, a call that is still open is cut off.
    """

    can_look_up: bool
    recognises_repeats: bool
    longest_call: timedelta


@dataclass(frozen=True, slots=True)
class Step:
    """One call of the plan, or its undo.

    Attributes:
        call: The position of the call in the plan, from zero.
        undo: Whether this takes the call back.
    """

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
    """The call that the current step makes or takes back."""
    return state.deal.plan.calls[current_step(state).call]


def repeat_key(envelope: Envelope, step: Step) -> Digest:
    """The key that lets a service recognise a repeated call.

    It stays the same after a restore.
    """
    return canonical.digest(
        "transactor.repeat-key.v1",
        {
            "exchange": envelope.exchange,
            "transaction": envelope.transaction,
            "call": step.call,
            "undo": step.undo,
        },
    )


def start_step(state: Committing, now: datetime) -> Decision[Committing] | Next:
    """Save the current step as started. Call this before sending.

    Returns:
        The state to save, or `Next.LOOK_UP` if the step was already sent.
    """
    if state.started_at is not None:
        return Next.LOOK_UP
    return Decision(replace(state, started_at=now))


def after_answer(
    state: Committing, answer: Answer, service: Service, now: datetime
) -> Progress | Next:
    """Decide what follows from a service's answer to the current step.

    Args:
        state: The deal, with the step saved as started.
        answer: What the service said.
        service: What the service is able to do.
        now: The current time.

    Returns:
        The decision to save, or what the worker does next if the state stays.
        The deal gets stuck if an undo fails, or if the outcome cannot be found
        out in time.

    Raises:
        ValueError: The step was never saved as started.
    """
    if state.started_at is None:
        raise ValueError("a step must be saved as started before it is sent")
    limit = timedelta(seconds=planned_call(state).wait_at_most_seconds)
    in_time = now < state.started_at + limit
    settle_from = now + service.longest_call
    stuck = Decision(
        Stuck(
            state.deal,
            state.signatures,
            state.direction,
            state.results,
            settle_from,
        )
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
            return (
                Next.SEND_AGAIN
                if in_time and service.recognises_repeats
                else stuck
            )


def ask_again(state: Stuck, now: datetime) -> Decision[Committing]:
    """Put a stuck deal back to committing, once the service works again.

    The service may know by now. The step gets a new waiting time. It counts as
    sent, so the worker looks it up before anything else.
    """
    return Decision(
        Committing(
            state.deal,
            state.signatures,
            state.direction,
            state.results,
            started_at=now,
        ),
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
    """Record what an operator found out about the unexplained step.

    Args:
        state: The stuck deal.
        done: Whether the step happened.
        now: The current time.
        reference: What the service calls it, such as a payment ID. A later
            refund needs it.
        reason: Why it did not happen.

    Returns:
        The next decision. Refused if it is too early to settle, or if an undo
        is said not to have happened.
    """
    if now < state.settle_from:
        return Refused(Problem.TOO_EARLY)
    if state.direction is Direction.UNDOING and not done:
        return Refused(Problem.NOT_ALLOWED)
    return _finish_step(
        state,
        now,
        done=done,
        reference=reference,
        reason=reason,
        by_operator=True,
    )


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
        return Decision(
            Committed(deal, signatures, results, now),
            ledger=transitions.transfers(deal),
        )
    if direction is Direction.UNDOING and not _to_undo(results):
        releases = tuple(
            Release(h.asset, h.source, h.quantity) for h in deal.plan.holds
        )
        return Decision(
            RolledBack(deal, signatures, results, now), ledger=releases
        )
    return Decision(
        Committing(deal, signatures, direction, results), start_worker=True
    )


def _to_undo(results: tuple[StepResult, ...]) -> list[int]:
    """Calls that happened and are not undone yet, latest first."""
    undone = {result.call for result in results if result.undo}
    happened = [
        result.call for result in results if result.done and not result.undo
    ]
    return [call for call in reversed(happened) if call not in undone]
