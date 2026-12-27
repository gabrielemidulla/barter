"""What an operator sees of the exchange's deals."""

import json

from sqlalchemy import Connection

from transactor.core import effects as fx
from transactor.core.states import (
    Cancelled,
    Committed,
    Committing,
    RolledBack,
    Stuck,
    Transaction,
)
from transactor.protocol.ids import TransactionId
from transactor.server import errors
from transactor.server.exchange import Exchange
from transactor.server.storage import deals, erasures


def summary(exchange: Exchange) -> str:
    """How many deals are in each state, and which ones need an operator."""

    def work(connection: Connection) -> list[str]:
        counts = deals.count_states(connection)
        lines = [
            f"{counts.get(name, 0):>8}  {name}" for name in deals.NAMES.values()
        ]
        stuck = deals.with_state(connection, "stuck", limit=100)
        if stuck:
            lines += ["", "Stuck, oldest first:"]
            lines += [f"  {transaction}" for transaction, _ in stuck]
            lines += ["", "See one with: transactor show <transaction>"]
        return lines

    return "\n".join(exchange.database.run(work))


def details(exchange: Exchange, transaction: TransactionId) -> str:
    """Describe one deal in text.

    The deal, what became of each of its effects, and what an operator can do.
    """

    def work(connection: Connection) -> tuple[Transaction | None, bool]:
        found = deals.load(connection, transaction)
        return found, found is None and erasures.is_erased(
            connection, transaction
        )

    state, erased = exchange.database.run(work)
    if erased:
        return f"{transaction}: erased. Only its entries in the log are left."
    if state is None:
        raise errors.not_found()
    envelope = state.deal.envelope
    lines = [
        f"{transaction}: {deals.NAMES[type(state)]}",
        (
            f"Template: {envelope.template.name} version"
            f" {envelope.template.version}"
        ),
        *(
            f"{p.role.capitalize()}: {p.agent}, for {p.principal}"
            for p in envelope.parties
        ),
    ]
    if isinstance(state, Cancelled):
        lines.append(f"Reason: {state.reason}")
    lines += _holds(state)
    if isinstance(state, Committing | Stuck | Committed | RolledBack):
        lines += _steps(state)
    if isinstance(state, Stuck):
        lines += _advice(state)
    return "\n".join(lines)


def _holds(state: Transaction) -> list[str]:
    match state:
        case Committing() | Stuck():
            status = "reserved"
        case Committed():
            status = "moved"
        case _:
            status = "not reserved"
    return [
        f"  {status}: {hold.quantity} {hold.asset.name} of {hold.source.owner}"
        for hold in state.deal.plan.holds
    ]


def _steps(state: Committing | Stuck | Committed | RolledBack) -> list[str]:
    ended = {
        fx.Step(result.call, result.undo): result for result in state.results
    }
    current = (
        fx.current_step(state)
        if isinstance(state, Committing | Stuck)
        else None
    )
    steps = [
        fx.Step(number, undo=False)
        for number in range(len(state.deal.plan.calls))
    ]
    steps += [step for step in ended if step.undo]
    if current is not None and current not in steps:
        steps.append(current)
    lines: list[str] = []
    for step in steps:
        call = state.deal.plan.calls[step.call]
        result = ended.get(step)
        if result is not None:
            status = "done" if result.done else "failed"
            status += (
                f", reference {result.reference}" if result.reference else ""
            )
            status += f", because: {result.reason}" if result.reason else ""
            status += ", according to an operator" if result.by_operator else ""
        elif step == current:
            waiting = isinstance(state, Committing) and state.started_at is None
            status = "next" if waiting else "sent, result not known"
        else:
            status = "not sent"
        lines.append(
            f"  step {step}: {call.service} {call.operation}: {status}"
        )
    return lines


def _advice(state: Stuck) -> list[str]:
    step, call = fx.current_step(state), fx.planned_call(state)
    transaction = state.deal.envelope.transaction
    choices = "--done" if step.undo else "--done or --failed"
    return [
        "",
        f"Find out at {call.service} what became of step {step}.",
        f"  Repeat key: {fx.repeat_key(state.deal.envelope, step)}",
        f"  Request: {json.dumps(call.request)}",
        f"If {call.service} works again, let the worker ask:",
        f"  transactor ask-again {transaction}",
        (
            "Otherwise record it yourself, from"
            f" {state.settle_from:%Y-%m-%d %H:%M:%S} UTC:"
        ),
        f"  transactor settle {transaction} {step} {choices}",
    ]
