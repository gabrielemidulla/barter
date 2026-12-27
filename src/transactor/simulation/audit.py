"""Checks to run after a simulation.

They check that nothing was lost, done twice or left half done.
"""

from collections import Counter
from collections.abc import Iterator
from datetime import timedelta

from sqlalchemy import Connection, select

from transactor.core import effects
from transactor.core.effects import Step
from transactor.core.ledger import (
    AssetId,
    Balance,
    Change,
    Hold,
    Ledger,
    LedgerError,
    Release,
    Transfer,
)
from transactor.core.states import (
    Accepted,
    Cancelled,
    Committed,
    Committing,
    Draft,
    Proposed,
    RolledBack,
    Stuck,
    Transaction,
)
from transactor.protocol import receipts
from transactor.protocol.amounts import ZERO, Amount
from transactor.protocol.canonical import Digest
from transactor.protocol.ids import TransactionId
from transactor.protocol.receipts import Outcome
from transactor.server.storage import deals, ledger, log, tables
from transactor.simulation.runner import Simulation

_PATIENCE = timedelta(hours=2)
_OUTCOMES = {
    "committed": Outcome.COMMITTED,
    "cancelled": Outcome.CANCELLED,
    "rolled-back": Outcome.ROLLED_BACK,
}


def find_problems(simulation: Simulation) -> list[str]:
    """What is wrong, or nothing at all."""
    simulation.collect_receipts()

    def work(connection: Connection) -> list[str]:
        try:
            log.verify(connection)
        except ValueError as error:
            return [str(error)]
        found = {
            state.deal.envelope.transaction: state
            for state in deals.load_all(connection)
        }
        return [
            *_check_movements(connection, found),
            *_check_progress(connection, simulation, found),
            *_check_ledger(connection, found),
            *_check_services(simulation, found),
            *_check_receipts(simulation, found),
        ]

    return simulation.exchange.database.run(work)


def _check_movements(
    connection: Connection, found: dict[TransactionId, Transaction]
) -> Iterator[str]:
    """The log must vouch for every movement.

    Each deal must move just what it says.
    """
    moved: dict[TransactionId, tuple[Change, ...]] = {}
    rows = {
        row.log_position: row
        for row in connection.execute(select(tables.movements))
    }
    for entry in log.read(
        connection,
        connection.execute(select(tables.log_head.c.position)).scalar_one(),
    ):
        row, hashed = (
            rows.pop(entry.position, None),
            entry.body.get("movements"),
        )
        if row is None and hashed is None:
            continue
        changes = () if row is None else ledger.read_changes(row.changes)
        if row is None or ledger.hash_changes(changes, row.salt) != hashed:
            yield (
                f"the movements at log entry {entry.position} are not what was"
                " logged"
            )
        if entry.kind == "transaction":
            deal = TransactionId(str(entry.body["transaction"]))
            moved[deal] = moved.get(deal, ()) + changes
    if rows:
        yield "there are movements that the log does not mention"
    for transaction, state in found.items():
        if moved.get(transaction, ()) != _expected(state):
            yield f"{transaction} did not move what it says"


def _expected(state: Transaction) -> tuple[Change, ...]:
    planned = state.deal.plan.holds
    holds = tuple(
        Hold(hold.asset, hold.source, hold.quantity) for hold in planned
    )
    match state:
        case Committing() | Stuck():
            return holds
        case RolledBack():
            released = (
                Release(hold.asset, hold.source, hold.quantity)
                for hold in planned
            )
            return (*holds, *released)
        case Committed():
            given = (
                Transfer(h.asset, h.source, h.target, h.quantity)
                for h in planned
            )
            return (*holds, *given)
        case _:
            return ()


def _check_progress(
    connection: Connection,
    simulation: Simulation,
    found: dict[TransactionId, Transaction],
) -> Iterator[str]:
    """No deal may be forgotten.

    Someone must be due to do something about it.
    """
    now = simulation.clock.now
    due = {
        row.transaction: row.due_at
        for row in connection.execute(select(tables.jobs))
    }
    for transaction, state in found.items():
        match state:
            case Committing():
                at = due.pop(transaction, None)
                fine = at is not None and at >= now - _PATIENCE
            case Stuck():
                fine = transaction in due and due.pop(transaction) is None
            case Draft() | Proposed() | Accepted():
                fine = state.deal.envelope.expires_at >= now - _PATIENCE
            case _:
                fine = True
        if not fine:
            yield f"{transaction} was forgotten halfway"
    if due:
        yield "there are jobs for deals that have ended"


def _check_ledger(
    connection: Connection, found: dict[TransactionId, Transaction]
) -> Iterator[str]:
    """Every balance must follow from the movements.

    Balances must add up to what was issued.
    """
    stored = {
        ledger.slot_of(row): Balance(row.total, row.held)
        for row in connection.execute(select(tables.balances))
    }
    replayed = Ledger()
    try:
        for changes in connection.execute(
            select(tables.movements.c.changes).order_by(
                tables.movements.c.position
            )
        ).scalars():
            replayed = replayed.apply(ledger.read_changes(changes))
    except LedgerError:
        yield "the movements take more than there was"
    if {k: v for k, v in replayed.balances.items() if v.total} != {
        k: v for k, v in stored.items() if v.total
    }:
        yield "the balances do not follow from the movements"

    totals: dict[AssetId, Amount] = {}
    for (_, asset), balance in stored.items():
        totals[asset] = totals.get(asset, ZERO) + balance.total
    for row in connection.execute(select(tables.assets)):
        asset = AssetId(issuer=row.issuer, name=row.asset)
        if totals.get(asset, ZERO) != row.issued:
            yield f"the {asset.name} of {asset.issuer} do not add up"

    reserved: dict[object, Amount] = {}
    for state in found.values():
        if isinstance(state, Committing | Stuck):
            for hold in state.deal.plan.holds:
                slot = (hold.source, hold.asset)
                reserved[slot] = reserved.get(slot, ZERO) + hold.quantity
    if reserved != {
        slot: balance.held for slot, balance in stored.items() if balance.held
    }:
        yield (
            "the reserved units are not those of the deals that are committing"
        )


def _check_services(
    simulation: Simulation, found: dict[TransactionId, Transaction]
) -> Iterator[str]:
    """What the outside services really did must be what the deals say."""
    happened: Counter[Digest] = Counter(
        call.key
        for service in simulation.services.values()
        for call in service.happened
    )
    if any(times > 1 for times in happened.values()):
        yield "an outside service did the same thing twice"
    unexplained = set(happened)
    for transaction, state in found.items():
        envelope, calls = state.deal.envelope, range(len(state.deal.plan.calls))
        done = {
            n
            for n in calls
            if effects.repeat_key(envelope, Step(n, undo=False)) in happened
        }
        undone = {
            n
            for n in calls
            if effects.repeat_key(envelope, Step(n, undo=True)) in happened
        }
        unexplained -= {
            effects.repeat_key(envelope, Step(n, undo=undo))
            for n in calls
            for undo in (False, True)
        }
        match state:
            case Committed():
                right = done == set(calls) and not undone
            case RolledBack():
                right = done == undone
            case Committing() | Stuck():
                right = undone <= done
            case _:
                right = not done and not undone
        if not right:
            yield f"{transaction} says something else than the outside services"
    if unexplained:
        yield "an outside service did something that belongs to no deal"


def _check_receipts(
    simulation: Simulation, found: dict[TransactionId, Transaction]
) -> Iterator[str]:
    """Every agent must hold its receipts.

    It needs a genuine one of every deal that it signed and that ended.
    """
    key = simulation.exchange.key.public
    for participant in simulation.participants:
        kept = participant.records.kept
        for transaction, info in kept.items():
            receipt = receipts.verify(info.token, key, info.content)
            state = deals.NAMES[type(found[transaction])]
            if not receipt.simulated or receipt.outcome is not _OUTCOMES.get(
                state
            ):
                yield f"{participant.id} has a wrong receipt of {transaction}"
        for transaction, state in found.items():
            if (
                isinstance(state, Committed | Cancelled | RolledBack)
                and participant.id in deals.first_signatures(state)
                and transaction not in kept
            ):
                yield f"{participant.id} has no receipt of {transaction}"
