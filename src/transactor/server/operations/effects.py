"""Move a committing deal forward, one saved step at a time.

The worker calls `start` before it contacts a service and `record` after. Both
refuse to save anything for a worker that has lost its job to another one.
"""

from collections.abc import Container
from dataclasses import replace
from datetime import datetime, timedelta

from sqlalchemy import Connection
import structlog

from transactor.core import effects as fx
from transactor.core.decisions import Decision, Problem, Refused
from transactor.core.ledger import Ledger
from transactor.core.states import Committing, Stuck
from transactor.protocol.ids import ServiceName, TransactionId
from transactor.server import errors
from transactor.server.errors import ProblemError
from transactor.server.exchange import Exchange
from transactor.server.storage import deals, jobs, ledger
from transactor.server.storage.jobs import Job

_FIRST_LOOK = timedelta(seconds=1)
_SLOWEST_LOOK = timedelta(minutes=1)
_NOT_FOR_US = timedelta(minutes=1)
_log = structlog.stdlib.get_logger()


def can_do(
    exchange: Exchange, job: Job, services: Container[ServiceName]
) -> bool:
    """Whether this worker may carry out the job. If not, the job is put off."""

    def work(connection: Connection) -> bool:
        state = deals.load(connection, job.transaction)
        if state is None:
            return False
        signed = state.deal.envelope.template
        installed = exchange.library.get(signed.name, signed.version)
        if job.service not in services:
            _log.error(
                "this worker is not connected to a service", service=job.service
            )
        elif installed is None or installed.hash != signed.hash:
            # The service may have moved since. A new one would not know the
            # calls that the old one already carried out, and would do them
            # again.
            _log.error(
                "this worker lacks a template",
                name=signed.name,
                version=signed.version,
            )
        else:
            return True
        jobs.keep(connection, job, exchange.clock() + _NOT_FOR_US)
        return False

    return exchange.database.run(work)


def start(exchange: Exchange, job: Job) -> tuple[Committing, bool] | None:
    """The step to work on, and whether it may already have been sent.

    None if there is none.
    """

    def work(connection: Connection) -> tuple[Committing, bool] | None:
        state = deals.lock(connection, job.transaction)
        if not jobs.lock(connection, job) or not isinstance(state, Committing):
            return None
        now = exchange.clock()
        match fx.start_step(state, now):
            case Decision() as decision:
                new = exchange.recorder.save(
                    connection, state, decision, Ledger(), now
                )
                return new, False
            case _:
                return state, True

    return exchange.database.run(work)


def record(
    exchange: Exchange, job: Job, answer: fx.Answer, service: fx.Service
) -> bool:
    """Save what the service answered.

    True if the same call must now be sent again.
    """

    def work(connection: Connection) -> bool:
        state = deals.lock(connection, job.transaction)
        if not jobs.lock(connection, job) or not isinstance(state, Committing):
            _log.warning("another worker has taken over")
            return False
        now = exchange.clock()
        match fx.after_answer(state, answer, service, now):
            case fx.Next.SEND_AGAIN:
                return True
            case fx.Next.LOOK_UP:
                jobs.ask_later(connection, job, _next_look(state, now))
            case Decision() as decision:
                _save(connection, exchange, state, decision, now)
        return False

    return exchange.database.run(work)


def record_found(
    exchange: Exchange,
    transaction: TransactionId,
    step: fx.Step,
    answer: fx.Answer,
    service: fx.Service,
) -> bool:
    """During a recovery: a service says that it knows this step.

    True if there is another one.

    The database may have forgotten that the step was ever sent.
    """

    def work(connection: Connection) -> bool:
        state = deals.lock(connection, transaction)
        if not isinstance(state, Committing):
            return False
        if fx.current_step(state) != step:
            # Another operator was faster. The answer says nothing about the
            # next step.
            return True
        now = exchange.clock()
        state = replace(state, started_at=state.started_at or now)
        match fx.after_answer(state, answer, service, now):
            case Decision() as decision:
                _save(
                    connection, exchange, state, decision, now, recovering=True
                )
                return isinstance(decision.state, Committing)
            case _:
                return False

    return exchange.database.run(work)


def _next_look(state: Committing, now: datetime) -> datetime:
    """Soon at first, then less and less often.

    The last look is when the time runs out.
    """
    started = state.started_at or now
    wait = min(max((now - started) / 2, _FIRST_LOOK), _SLOWEST_LOOK)
    limit = started + timedelta(
        seconds=fx.planned_call(state).wait_at_most_seconds
    )
    return min(now + wait, limit)


def _save(
    connection: Connection,
    exchange: Exchange,
    state: Committing | Stuck,
    decision: fx.Progress,
    now: datetime,
    *,
    recovering: bool = False,
) -> None:
    changes = bool(decision.ledger)
    accounts = ledger.load(
        connection, ledger.slots_of(state.deal) if changes else (), lock=changes
    )
    new = exchange.recorder.save(
        connection, state, decision, accounts, now, recovering=recovering
    )
    if isinstance(new, Stuck):
        _log.error("a deal is stuck", step=str(fx.current_step(new)))


def settle(
    exchange: Exchange,
    transaction: TransactionId,
    step: str,
    *,
    done: bool,
    reference: str | None = None,
    reason: str | None = None,
) -> None:
    """Record what an operator found out about a stuck step.

    It is the step that nobody could explain. They name the step, so
    that two operators can never settle two different ones by accident.
    """
    if reference is not None and not fx.is_reference(reference):
        raise errors.invalid(
            "The reference must be plain text of 1 to 500 characters."
        )
    reason = None if reason is None else fx.as_reason(reason)

    def work(connection: Connection) -> None:
        state = _stuck(connection, transaction)
        if str(fx.current_step(state)) != step:
            raise errors.refused(Problem.WRONG_STATE)
        now = exchange.clock()
        match fx.settle(
            state, done=done, now=now, reference=reference, reason=reason
        ):
            case Refused(problem=problem):
                raise errors.refused(problem)
            case Decision() as decision:
                _save(connection, exchange, state, decision, now)

    exchange.database.run(work)


def ask_again(exchange: Exchange, transaction: TransactionId) -> None:
    """Let the worker look up a stuck step once more.

    For when the service works again.
    """

    def work(connection: Connection) -> None:
        state = _stuck(connection, transaction)
        now = exchange.clock()
        _save(connection, exchange, state, fx.ask_again(state, now), now)

    exchange.database.run(work)


def _stuck(connection: Connection, transaction: TransactionId) -> Stuck:
    state = deals.lock(connection, transaction)
    if state is None:
        raise errors.not_found()
    if not isinstance(state, Stuck):
        raise ProblemError(409, Problem.WRONG_STATE, "This deal is not stuck.")
    return state
