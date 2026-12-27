"""Reads and writes deals. A loaded deal is always one of the eight state types."""

from collections.abc import Iterator
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import (
    ColumnElement,
    Connection,
    Row,
    and_,
    exists,
    func,
    insert,
    not_,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert as upsert

from transactor.core.deal import Deal
from transactor.core.erasure import refundable_until
from transactor.core.states import (
    Accepted,
    Cancelled,
    Committed,
    Committing,
    Direction,
    Draft,
    Proposed,
    RolledBack,
    StepResult,
    Stuck,
    Transaction,
)
from transactor.protocol.amounts import ZERO, Amount
from transactor.protocol.api import StateName
from transactor.protocol.canonical import Salt
from transactor.protocol.envelope import LinkKind, Suggestion
from transactor.protocol.ids import AgentId, Currency, TemplateName, TransactionId
from transactor.server.storage.rules import DealRules
from transactor.server.storage.tables import (
    commitments,
    contents,
    transaction_parties,
    transactions,
)

NAMES: dict[type[Transaction], StateName] = {
    Draft: "draft",
    Proposed: "proposed",
    Accepted: "accepted",
    Committing: "committing",
    Stuck: "stuck",
    Committed: "committed",
    Cancelled: "cancelled",
    RolledBack: "rolled-back",
}
OPEN = ("draft", "proposed", "accepted")
RUNNING: tuple[StateName, ...] = ("draft", "proposed", "accepted", "committing", "stuck")
BINDING = ("committing", "stuck", "committed")


def lock(
    connection: Connection, transaction: TransactionId, *, shared: bool = False
) -> Transaction | None:
    """Wait until nobody else is changing this deal, then load it."""
    connection.execute(
        select(transactions.c.id)
        .where(transactions.c.id == transaction)
        .with_for_update(read=shared, key_share=not shared)
    ).all()
    # A second query, because the first one can have started before the change we waited for.
    return load(connection, transaction)


def load(connection: Connection, transaction: TransactionId) -> Transaction | None:
    row = connection.execute(_everything().where(transactions.c.id == transaction)).one_or_none()
    return None if row is None else _state(row)


def load_all(connection: Connection) -> Iterator[Transaction]:
    """Oldest first, in small parts."""
    query = _everything().order_by(transactions.c.position)
    for row in connection.execute(query.execution_options(yield_per=500)):
        yield _state(row)


def add(connection: Connection, draft: Draft, results_salt: Salt) -> None:
    deal, envelope = draft.deal, draft.deal.envelope
    connection.execute(
        insert(transactions).values(
            id=envelope.transaction,
            state=NAMES[Draft],
            envelope=envelope,
            rules=DealRules.of(deal),
            public=deal.public,
            template_name=envelope.template.name,
            template_version=envelope.template.version,
            link_kind=envelope.link.kind if envelope.link else None,
            link_to=envelope.link.transaction if envelope.link else None,
            expires_at=envelope.expires_at,
            signatures=(),
        )
    )
    connection.execute(
        insert(transaction_parties),
        [
            {
                "transaction": envelope.transaction,
                "agent": party.agent,
                "role": party.role,
                "initiator": party.agent == envelope.initiator,
            }
            for party in envelope.parties
        ],
    )
    connection.execute(
        insert(contents).values(
            transaction=envelope.transaction,
            content=deal.content,
            results=(),
            results_salt=results_salt,
        )
    )


def save(connection: Connection, state: Transaction) -> None:
    transaction = state.deal.envelope.transaction
    signatures = () if isinstance(state, Draft) else state.signatures
    values: dict[str, Any] = {
        "state": NAMES[type(state)],
        "signatures": signatures,
        "proposed": bool(signatures),
        "direction": None,
        "started_at": None,
        "settle_from": None,
        "reason": None,
        "ended_at": None,
        "erase_from": None,
    }
    match state:
        case Committing():
            values |= {"direction": state.direction, "started_at": state.started_at}
        case Stuck():
            values |= {"direction": state.direction, "settle_from": state.settle_from}
        case Cancelled():
            values |= {"reason": str(state.reason), "ended_at": state.ended_at}
        case Committed() | RolledBack():
            values |= {"ended_at": state.ended_at}
        case Draft() | Proposed() | Accepted():
            pass
    if isinstance(state, Committed | Cancelled | RolledBack) and state.deal.personal:
        values["erase_from"] = refundable_until(state)
    connection.execute(update(transactions).where(transactions.c.id == transaction).values(values))
    if isinstance(state, Committing | Stuck | Committed | RolledBack):
        connection.execute(
            update(contents)
            .where(contents.c.transaction == transaction)
            .values(results=state.results)
        )
    if signers := first_signatures(state):
        connection.execute(
            update(transaction_parties)
            .where(
                transaction_parties.c.transaction == transaction,
                transaction_parties.c.agent.in_(list(signers)),
            )
            .values(signed=True)
        )
    _save_commitments(connection, state)


def _save_commitments(connection: Connection, state: Transaction) -> None:
    if isinstance(state, Draft):
        return
    transaction = state.deal.envelope.transaction
    if isinstance(state, Cancelled | RolledBack):
        connection.execute(
            update(commitments).where(commitments.c.transaction == transaction).values(counts=False)
        )
        return
    rows: list[dict[str, Any]] = []
    for agent, signed_at in first_signatures(state).items():
        totals: dict[Currency, Amount] = {}
        for money in state.deal.plan.committed_by(agent):
            totals[money.currency] = totals.get(money.currency, ZERO) + money.amount
        rows += [
            {
                "transaction": transaction,
                "agent": agent,
                "currency": currency,
                "amount": amount,
                "signed_at": signed_at,
                "counts": True,
            }
            for currency, amount in totals.items()
        ]
    if rows:
        connection.execute(upsert(commitments).values(rows).on_conflict_do_nothing())


def first_signatures(state: Transaction) -> dict[AgentId, datetime]:
    signed: dict[AgentId, datetime] = {}
    if not isinstance(state, Draft):
        for signature in state.signatures:
            signed.setdefault(signature.agent, signature.recorded_at)
    return signed


def save_suggestion(
    connection: Connection, transaction: TransactionId, suggestion: Suggestion
) -> None:
    connection.execute(
        update(contents).where(contents.c.transaction == transaction).values(suggestion=suggestion)
    )


def suggestion_for(connection: Connection, transaction: TransactionId) -> Suggestion | None:
    return connection.execute(
        select(contents.c.suggestion).where(contents.c.transaction == transaction)
    ).scalar_one_or_none()


def results_salt(connection: Connection, transaction: TransactionId) -> Salt:
    return connection.execute(
        select(contents.c.results_salt).where(contents.c.transaction == transaction)
    ).scalar_one()


def reversals_of(
    connection: Connection, original: TransactionId, but_not: TransactionId
) -> list[Transaction]:
    rows = connection.execute(
        _everything().where(
            transactions.c.link_to == original,
            transactions.c.link_kind == LinkKind.REVERSES,
            transactions.c.id != but_not,
            transactions.c.state.in_(BINDING),
        )
    )
    return [_state(row) for row in rows]


def replaced_by(
    connection: Connection, original: TransactionId, but_not: TransactionId
) -> TransactionId | None:
    return connection.execute(
        select(transactions.c.id)
        .where(
            transactions.c.link_to == original,
            transactions.c.link_kind == LinkKind.REPLACES,
            transactions.c.id != but_not,
            transactions.c.proposed,
        )
        .limit(1)
    ).scalar_one_or_none()


def _is_open() -> ColumnElement[bool]:
    return transactions.c.state.in_(OPEN)


def has_ended(connection: Connection, transaction: TransactionId) -> bool:
    query = select(transactions.c.ended_at).where(transactions.c.id == transaction)
    return connection.execute(query).scalar_one_or_none() is not None


def is_binding_or_ended(connection: Connection, transaction: TransactionId) -> bool:
    query = select(transactions.c.id).where(transactions.c.id == transaction, not_(_is_open()))
    return connection.execute(query).one_or_none() is not None


def ids_with_state(connection: Connection, *states: StateName) -> list[TransactionId]:
    query = select(transactions.c.id).where(transactions.c.state.in_(states))
    return list(connection.execute(query.order_by(transactions.c.position)).scalars())


def signed_and_open(connection: Connection, agent: AgentId) -> list[TransactionId]:
    query = (
        select(transactions.c.id)
        .join(transaction_parties)
        .where(_is_open(), transaction_parties.c.agent == agent, transaction_parties.c.signed)
    )
    return list(connection.execute(query).scalars())


def open_with_template(
    connection: Connection, name: TemplateName, version: int
) -> list[TransactionId]:
    query = select(transactions.c.id).where(
        _is_open(), transactions.c.template_name == name, transactions.c.template_version == version
    )
    return list(connection.execute(query).scalars())


def open_after_deadline(connection: Connection, now: datetime) -> list[TransactionId]:
    query = (
        select(transactions.c.id)
        .where(_is_open(), transactions.c.expires_at <= now)
        .order_by(transactions.c.position)
    )
    return list(connection.execute(query).scalars())


def with_state(
    connection: Connection, state: StateName, limit: int
) -> list[tuple[TransactionId, datetime | None]]:
    """The oldest deals in this state, and from when they can be settled."""
    rows = connection.execute(
        select(transactions.c.id, transactions.c.settle_from)
        .where(transactions.c.state == state)
        .order_by(transactions.c.position)
        .limit(limit)
    )
    return [(row.id, row.settle_from) for row in rows]


def count_states(connection: Connection) -> dict[StateName, int]:
    query = select(transactions.c.state, func.count()).group_by(transactions.c.state)
    return {row[0]: row[1] for row in connection.execute(query)}


def count_running(connection: Connection) -> dict[StateName, int]:
    """Every deal that has not ended, by state. Quick, however many have ended."""
    query = (
        select(transactions.c.state, func.count())
        .where(transactions.c.ended_at.is_(None))
        .group_by(transactions.c.state)
    )
    counts = {row[0]: row[1] for row in connection.execute(query)}
    return {state: counts.get(state, 0) for state in RUNNING}


def count_open(connection: Connection, agent: AgentId) -> int:
    """Only those the agent started itself. Others cannot use up its allowance."""
    query = (
        select(func.count())
        .select_from(transactions.join(transaction_parties))
        .where(_is_open(), transaction_parties.c.agent == agent, transaction_parties.c.initiator)
    )
    return connection.execute(query).scalar_one()


def _is_on_show() -> ColumnElement[bool]:
    """A public listing that nobody has closed."""
    reversal = transactions.alias()
    closed = exists().where(
        reversal.c.link_to == transactions.c.id,
        reversal.c.link_kind == LinkKind.REVERSES,
        reversal.c.state.in_(BINDING),
    )
    return and_(transactions.c.public, transactions.c.state == "committed", not_(closed))


def is_on_show(connection: Connection, transaction: TransactionId) -> bool:
    query = select(transactions.c.id).where(transactions.c.id == transaction, _is_on_show())
    return connection.execute(query).one_or_none() is not None


def changed(
    connection: Connection,
    agent: AgentId,
    after: int,
    up_to: int,
    *,
    limit: int,
    ended_after: datetime | None,
) -> list[tuple[int, Transaction]]:
    """The agent's deals that someone else changed between two entries of the log.

    `ended_after` leaves out those that ended before.
    """
    news = transaction_parties.c.news
    query = (
        _everything()
        .add_columns(news)
        .join(transaction_parties)
        .where(transaction_parties.c.agent == agent, news > after, news <= up_to)
    )
    if ended_after is not None:
        ended = transactions.c.ended_at
        query = query.where(or_(ended.is_(None), ended > ended_after))
    rows = connection.execute(query.order_by(news).limit(limit))
    return [(row.news, _state(row)) for row in rows]


type Scope = Literal["mine", "public"]


def find(
    connection: Connection,
    agent: AgentId,
    *,
    scope: Scope,
    initiator: AgentId | None,
    states: list[StateName],
    after: int,
    limit: int,
) -> list[tuple[int, Transaction]]:
    query = _everything().where(transactions.c.position > after)
    if scope == "mine":
        query = query.join(transaction_parties).where(
            transaction_parties.c.agent == agent,
            # Nobody else hears about a deal that was never proposed.
            or_(transactions.c.proposed, transaction_parties.c.initiator),
        )
    else:
        query = query.where(_is_on_show())
    if initiator is not None:
        started = transaction_parties.alias()
        query = query.join(started, started.c.transaction == transactions.c.id).where(
            started.c.agent == initiator, started.c.initiator
        )
    if states:
        query = query.where(transactions.c.state.in_(states))
    rows = connection.execute(query.order_by(transactions.c.position).limit(limit))
    return [(row.position, _state(row)) for row in rows]


def _everything() -> Any:
    return select(transactions, contents.c.content, contents.c.results).join(
        contents, contents.c.transaction == transactions.c.id
    )


def _state(row: Row[Any]) -> Transaction:
    deal: Deal = row.rules.deal(row.envelope, row.content, public=row.public)
    signatures = row.signatures
    results: tuple[StepResult, ...] = row.results
    match row.state:
        case "draft":
            return Draft(deal)
        case "proposed":
            return Proposed(deal, signatures)
        case "accepted":
            return Accepted(deal, signatures)
        case "committing":
            return Committing(deal, signatures, Direction(row.direction), results, row.started_at)
        case "stuck":
            return Stuck(deal, signatures, Direction(row.direction), results, row.settle_from)
        case "committed":
            return Committed(deal, signatures, results, row.ended_at)
        case "cancelled":
            return Cancelled(deal, signatures, row.reason, row.ended_at)
        case "rolled-back":
            return RolledBack(deal, signatures, results, row.ended_at)
        case other:
            raise RuntimeError(f"unknown state in the database: {other}")
