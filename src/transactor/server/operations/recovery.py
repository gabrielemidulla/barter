"""What an operator does after a backup was restored, or a second copy took over.

1. `start`: this is the database now. Repeat every revocation and erasure it may have lost.
2. `hand_in`: agents send the receipts and unfinished deals that they kept.
3. `enter`: put back every deal that a receipt proves.
4. Ask the outside services about the rest. See `worker/recovery.py`.
5. `finish`: open again.
"""

from collections.abc import Collection, Container, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum, auto
from typing import Any

import structlog
from pydantic import JsonValue, ValidationError
from sqlalchemy import Connection, delete, func, select, update
from sqlalchemy import insert as add
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from transactor.core.deal import Deal
from transactor.core.ledger import LedgerError, NotEnoughError
from transactor.core.recovery import ended_as, missing_changes
from transactor.core.states import Transaction
from transactor.protocol.api import HandIn, ReceiptInfo, TransactionInfo
from transactor.protocol.canonical import Digest
from transactor.protocol.envelope import Content, Envelope
from transactor.protocol.handovers import earlier_keys, hand_over
from transactor.protocol.ids import AgentId, KeyId, PrincipalId, TransactionId
from transactor.protocol.keys import InvalidSignatureError, PublicKey, Token
from transactor.protocol.receipts import Outcome, Receipt, verify
from transactor.protocol.struct import Struct, Timestamp
from transactor.server.exchange import Exchange
from transactor.server.operations import agreements, people
from transactor.server.problems import ProblemError, invalid, not_found
from transactor.server.storage import deals, erasures, history, identity, ledger, log
from transactor.server.storage.recovery_list import RecoveryList
from transactor.server.storage.rules import DealRules
from transactor.server.storage.tables import (
    agents,
    handed_in,
    handovers,
    keys,
    logins,
    mandates,
    principals,
    receipts,
    templates,
)

_PURPOSE = "transactor-restored+jws"
_MOST_UNFINISHED = 1000
NOT_TRIED = "not entered yet"
"""It arrived only just now."""
_LONG_AGO = datetime(2000, 1, 1, tzinfo=UTC)
_log = structlog.stdlib.get_logger()


class Restored(Struct):
    """Signed by the exchange and written to the log, so nobody can hide that a gap is there."""

    at: Timestamp
    after_entry: Digest
    """The last entry that the restored database has."""
    lost_until: int | None
    """How far the lost log had come at least, if the recovery list says so."""


def state(exchange: Exchange) -> Mapping[str, Any]:
    """What agents have to know about a recovery, and about earlier receipt keys."""

    def work(connection: Connection) -> Mapping[str, Any]:
        since = history.recovering_from(connection)
        restored = None if since is None else log.newest(connection, "restored")
        return {
            "handovers": _handovers(connection),
            "recovering_from": since,
            "recovery": None if restored is None else restored.hash(),
        }

    return exchange.database.run(work)


def replace_receipt_key(exchange: Exchange, new: PublicKey) -> None:
    """The current key signs the new one. From then on the settings must name the new one."""

    def work(connection: Connection) -> None:
        token = hand_over(exchange.id, exchange.key, new)
        head = log.lock_head(connection)
        connection.execute(add(handovers).values(token=token))
        body: dict[str, JsonValue] = {"handover": token}
        log.append(connection, head, exchange.clock(), "receipt-key-replaced", body)

    exchange.database.run(work)


def _handovers(connection: Connection) -> tuple[Token, ...]:
    query = select(handovers.c.token).order_by(handovers.c.position)
    return tuple(connection.execute(query).scalars())


def _own_keys(connection: Connection, exchange: Exchange) -> set[KeyId]:
    """Every key that this exchange signed receipts with, as far as it can still prove."""
    current = exchange.key.public
    used = connection.execute(select(receipts.c.key).distinct()).scalars()
    earlier = earlier_keys(exchange.id, current, _handovers(connection))
    return {key.id for key in (current, *earlier, *used)}


# 1. Start


def start(exchange: Exchange, lost: RecoveryList | None) -> int:
    """All or nothing, and safe to repeat. Returns how many lost entries were repeated."""
    # Read first, because the folder can be slow and the database does not wait for long.
    entries = () if lost is None else tuple(lost.entries())
    checked = None if lost is None else lost.checked()

    def work(connection: Connection) -> int:
        last = log.newest(connection)
        finished = log.newest(connection, "recovery-finished")
        repeated = 0
        for entry in entries:
            if finished is not None and entry.at <= finished.at:
                continue  # An earlier recovery has dealt with it.
            if not log.has(connection, entry.hash()):
                _repeat(connection, entry)
                repeated += 1
        now = exchange.clock()
        history.start_recovery(connection, _LONG_AGO if last is None else last.at)
        head = log.lock_head(connection, recovering=True)
        lost_until = None
        if checked is not None and not log.has(connection, checked.hash):
            lost_until = checked.position
        gap = Restored(at=now, after_entry=head.hash, lost_until=lost_until)
        body: dict[str, JsonValue] = {"proof": exchange.key.sign(gap, _PURPOSE)}
        body |= gap.model_dump(mode="json")
        log.append(connection, head, now, "restored", body)
        return repeated

    return exchange.database.run(work)


def _repeat(connection: Connection, entry: log.Entry) -> None:
    """Do again what this entry says. When in doubt, take away more rather than less.

    The list holds no keys, mandates or logins, so an owner has to give those again.
    """
    body = entry.body
    match entry.kind:
        case "key-revoked" | "key-replaced":
            agent = AgentId(str(body["agent"]))
            connection.execute(
                update(keys)
                .where(keys.c.agent == agent, keys.c.created_at <= entry.at)
                .where(keys.c.id != str(body.get("key", "")))
                .values(active=False)
            )
            if entry.kind == "key-revoked":
                identity.start_revoking(connection, agent, entry.kind)
        case "mandate-revoked" | "mandate-given":
            agent = AgentId(str(body["agent"]))
            connection.execute(
                update(mandates)
                .where(mandates.c.agent == agent, mandates.c.created_at <= entry.at)
                .values(active=False)
            )
            if entry.kind == "mandate-revoked":
                identity.start_revoking(connection, agent, entry.kind)
        case "inventory-login-removed":
            owner = PrincipalId(str(body["principal"]))
            connection.execute(
                delete(logins).where(logins.c.kind == "inventory", logins.c.principal == owner)
            )
        case "template-disabled":
            connection.execute(
                update(templates)
                .where(templates.c.name == body["name"], templates.c.version == body["version"])
                .values(enabled=False)
            )
        case "erased":
            transaction = TransactionId(str(body["transaction"]))
            if deals.has_ended(connection, transaction):
                erasures.erase_content(connection, transaction, entry.at)
            else:
                # Its receipt is still needed to know how it ended. It is erased right after.
                erasures.remember(connection, transaction, entry.at)
        case "receipt-key-replaced":
            connection.execute(add(handovers).values(token=Token(str(body["handover"]))))
        case "identity-erased":
            erasures.erase_identity(connection, PrincipalId(str(body["principal"])))
        case other:
            raise ValueError(f"the recovery list has an unknown entry: {other}")


# 2. Agents hand in what they know


def hand_in(exchange: Exchange, agent: AgentId, item: HandIn) -> None:
    """Keep it for the operator. Sending the same deal again changes nothing."""

    def work(connection: Connection) -> None:
        # Slow if there are many receipts, so before everyone else waits for the lock.
        trusted = _own_keys(connection, exchange)
        # With this lock, `finish` cannot delete something that it has not looked at.
        log.lock_head(connection, recovering=True)
        if history.mode(connection) is not history.Mode.RECOVERING:
            raise ProblemError(409, "not-recovering", "The exchange is not being restored.")
        envelope = _check(item, trusted)
        if envelope.exchange != exchange.id or envelope.party(agent) is None:
            raise not_found()
        if item.unfinished is not None:
            _check_calls(exchange, item.unfinished)
        if item.unfinished is not None and _count_unfinished(connection, agent) >= _MOST_UNFINISHED:
            raise ProblemError(429, "too-many-open", "You have handed in too many of these.")
        connection.execute(
            insert(handed_in)
            .values(
                transaction=envelope.transaction,
                ended=item.receipt is not None,
                agent=agent,
                item=item,
                at=exchange.clock(),
            )
            .on_conflict_do_nothing()
        )

    exchange.database.run(work)


def _count_unfinished(connection: Connection, agent: AgentId) -> int:
    query = select(func.count()).where(handed_in.c.agent == agent, handed_in.c.ended.is_(False))
    return connection.execute(query).scalar_one()


def _check(item: HandIn, own_keys: Container[KeyId]) -> Envelope:
    """A receipt must be from this exchange. An unfinished deal only says where to look."""
    if item.receipt is not None:
        proof = item.receipt
        if proof.key.id not in own_keys:
            raise invalid("This receipt is not from this exchange.")
        try:
            return verify(proof.token, proof.key, proof.content).envelope
        except InvalidSignatureError as error:
            raise invalid(f"The receipt is not valid: {error}.") from error
    deal = _unfinished(item)
    if deal.content.hash() != deal.envelope.content or deal.id != deal.envelope.transaction:
        raise invalid("The terms are not the ones in the envelope.")
    return deal.envelope


def _unfinished(item: HandIn) -> TransactionInfo:
    assert item.unfinished is not None  # noqa: S101
    return item.unfinished


def _check_calls(exchange: Exchange, item: TransactionInfo) -> None:
    """Nobody signed this for the exchange, so it must not make us ask just anything."""
    try:
        deal = read_deal(exchange, item.envelope, item.content)
    except NotInstalledError:
        return  # The operator is told about it.
    except ValueError as error:
        raise invalid(f"This deal cannot be right: {error}.") from error
    signed = item.envelope.template
    installed = exchange.library.get(signed.name, signed.version)
    known = () if installed is None else installed.template.services
    if any(call.service not in known for call in deal.plan.calls):
        raise invalid("This deal calls a service that its template does not use.")


# 3. Enter what the receipts prove


class NotInstalledError(ValueError):
    """The operator has to install a template again."""


class Entered(Enum):
    """What became of a receipt."""

    KNOWN = auto()
    """The deal was still here."""
    BACK = auto()
    WITHOUT_UNITS = auto()
    """The deal is back, but its units could not be moved, because they are lost."""
    NOT_YET = auto()
    """The reason is kept for the operator, who can try again."""


@dataclass(frozen=True, slots=True)
class Proof:
    """A receipt that was handed in, with the deal that it is about."""

    info: ReceiptInfo
    receipt: Receipt
    deal: Deal


def waiting_receipts(exchange: Exchange) -> list[ReceiptInfo]:
    query = select(handed_in.c.item).where(handed_in.c.ended)
    items = exchange.database.run(lambda connection: connection.execute(query).scalars().all())
    return [item.receipt for item in items if item.receipt is not None]


type Sent = tuple[TransactionId, AgentId]
"""Names what one agent said about one deal."""


def unfinished(exchange: Exchange) -> dict[Sent, TransactionInfo]:
    query = (
        select(handed_in.c.transaction, handed_in.c.agent, handed_in.c.item)
        .where(handed_in.c.ended.is_(False))
        .order_by(handed_in.c.at)
    )
    rows = exchange.database.run(lambda connection: connection.execute(query).all())
    return {(row.transaction, row.agent): _unfinished(row.item) for row in rows}


def deal_of(info: ReceiptInfo) -> TransactionId:
    return verify(info.token, info.key, info.content).envelope.transaction


def problems(exchange: Exchange) -> list[tuple[TransactionId, str]]:
    """The deals whose end is not entered yet, and why."""
    return exchange.database.run(_problems)


def _problems(connection: Connection) -> list[tuple[TransactionId, str]]:
    query = select(handed_in.c.transaction, handed_in.c.problem).where(handed_in.c.ended)
    found = {row.transaction: row.problem or NOT_TRIED for row in connection.execute(query)}
    for transaction in erasures.not_done(connection):
        if not deals.has_ended(connection, transaction):
            found.setdefault(transaction, "it was erased, but nobody has handed in how it ended")
    return sorted(found.items())


def read_proof(exchange: Exchange, info: ReceiptInfo) -> Proof:
    """Raises ValueError if the template is missing here."""
    receipt = verify(info.token, info.key, info.content)
    return Proof(info, receipt, read_deal(exchange, receipt.envelope, info.content))


def read_deal(exchange: Exchange, envelope: Envelope, content: Content) -> Deal:
    """The rules of a deal are not in its envelope, only the hash of the template they are in."""
    signed = envelope.template
    installed = exchange.library.get(signed.name, signed.version)
    if installed is None or installed.hash != signed.hash:
        title = f"{signed.name} version {signed.version} is not installed as it was then"
        raise NotInstalledError(title)
    template = installed.template
    rules = DealRules.from_template(template)
    try:
        return rules.deal(envelope, content, public=template.public)
    except ValidationError as error:
        raise ValueError("the effects of this deal cannot be read") from error


def enter(
    exchange: Exchange,
    proof: Proof,
    references: list[str | None],
    *,
    without_units: bool = False,
) -> Entered:
    """`without_units`: if the units are lost and nobody issues them again, leave them out.

    The receipt is right even then. The deal must never look open, or it could happen twice.
    """
    transaction = proof.receipt.envelope.transaction

    def work(connection: Connection, *, move: bool = True) -> Entered:
        before = deals.lock(connection, transaction)
        is_lost = not _is_known(connection, before, proof)
        if is_lost:
            _enter(connection, exchange, before, proof, references, move=move)
        connection.execute(
            delete(handed_in).where(handed_in.c.transaction == transaction, handed_in.c.ended)
        )
        if not is_lost:
            return Entered.KNOWN
        return Entered.BACK if move else Entered.WITHOUT_UNITS

    try:
        try:
            return exchange.database.run(work)
        except NotEnoughError:
            if not without_units:
                raise
            return exchange.database.run(lambda connection: work(connection, move=False))
    except (ValueError, LedgerError, IntegrityError) as error:
        reason = (
            "it is linked to a deal, or uses a template, that is not here"
            if isinstance(error, IntegrityError)
            else str(error)
        )
        put_aside(exchange, transaction, reason)
        return Entered.NOT_YET


def put_aside(exchange: Exchange, transaction: TransactionId, reason: str) -> None:
    _log.warning("a receipt was not entered", transaction=transaction, reason=reason)
    exchange.database.run(
        lambda connection: connection.execute(
            update(handed_in)
            .where(handed_in.c.transaction == transaction, handed_in.c.ended)
            .values(problem=reason)
        )
    )


def _is_known(connection: Connection, before: Transaction | None, proof: Proof) -> bool:
    """Whether the database knows how this deal ended, or erased it before the backup."""
    transaction = proof.receipt.envelope.transaction
    found = connection.execute(
        select(receipts.c.token).where(receipts.c.transaction == transaction)
    ).scalar_one_or_none()
    if found is None:
        return False
    if before is not None and type(before) is not type(ended_as(proof.receipt, proof.deal, ())):
        raise ValueError("the exchange already has another receipt, with another end")
    return True


def _enter(
    connection: Connection,
    exchange: Exchange,
    before: Transaction | None,
    proof: Proof,
    references: list[str | None],
    *,
    move: bool,
) -> None:
    transaction = proof.receipt.envelope.transaction
    if before is not None and before.deal.envelope != proof.receipt.envelope:
        raise ValueError("the exchange knows this deal with other terms")
    erased = erasures.is_erased(connection, transaction)
    _add_missing_people(connection, proof.receipt.envelope, exchange.clock())
    after = ended_as(proof.receipt, proof.deal, references)
    changes = missing_changes(before, after) if move else ()
    accounts = ledger.load(
        connection, ledger.slots_of(proof.deal) if changes else (), lock=bool(changes)
    )
    now = exchange.clock()
    exchange.recorder.restore(
        connection, before, after, proof=proof.info, accounts=accounts, changes=changes, now=now
    )
    if erased:
        erasures.erase_content(connection, transaction, now)


def _add_missing_people(connection: Connection, envelope: Envelope, now: datetime) -> None:
    """Their owners can join again later. Until then these IDs can do nothing."""
    for party in envelope.parties:
        connection.execute(
            insert(principals).values(id=party.principal, created_at=now).on_conflict_do_nothing()
        )
        connection.execute(
            insert(agents)
            .values(
                id=party.agent,
                principal=party.principal,
                name="restored",
                listed=False,
                created_at=now,
            )
            .on_conflict_do_nothing()
        )


def check_started(exchange: Exchange) -> None:
    exchange.database.run(_check_started)


def _check_started(connection: Connection) -> None:
    match history.mode(connection):
        case history.Mode.CHANGED:
            raise ProblemError(409, "not-recovering", "Run `transactor recover start` first.")
        case history.Mode.OPEN:
            raise ProblemError(409, "not-recovering", "The exchange is not being restored.")
        case history.Mode.RECOVERING:
            pass


# 5. Open again


def finish(
    exchange: Exchange,
    *,
    left_out: Collection[TransactionId] = (),
    looked_at: Collection[Sent] = (),
    never_commit: Iterable[TransactionId] = (),
) -> None:
    """The caller has already asked the outside services, and shown what it found.

    `left_out` are the deals that the operator gives up, and `looked_at` is every unfinished deal
    that was looked up. Whatever arrived since then must not be lost.
    """

    def check(connection: Connection) -> int:
        _check_started(connection)
        left = [transaction for transaction, _ in _problems(connection)]
        sent = connection.execute(
            select(handed_in.c.transaction, handed_in.c.agent).where(handed_in.c.ended.is_(False))
        )
        if not set(left) <= set(left_out) or not {(r[0], r[1]) for r in sent} <= set(looked_at):
            title = "Some deals are not entered yet. `transactor recover status` lists them."
            raise ProblemError(409, "not-finished", title)
        running = _contradicted(connection)
        if running:
            # It has a receipt, so it must neither be cancelled nor happen again.
            title = f"{running[0]} has ended, as its receipt proves, but it is still open here."
            raise ProblemError(409, "not-finished", f"{title} Its receipt has to be entered first.")
        return len(left)

    exchange.database.run(check)
    agreements.cancel_each(exchange, never_commit, "lost-in-restore", recovering=True)

    def work(connection: Connection) -> list[AgentId]:
        head = log.lock_head(connection, recovering=True)
        body: dict[str, JsonValue] = {"left_out": check(connection)}
        log.append(connection, head, exchange.clock(), "recovery-finished", body)
        connection.execute(delete(handed_in))
        history.end_recovery(connection)
        return list(
            connection.execute(select(agents.c.id).where(agents.c.revoking.is_not(None))).scalars()
        )

    # Their keys and mandates are gone already, so nobody can commit these deals meanwhile.
    for agent in exchange.database.run(work):
        people.finish_revoking(exchange, agent)


def _contradicted(connection: Connection) -> list[TransactionId]:
    """Deals that are open or committing here, although a receipt says how they ended."""
    query = select(handed_in.c.transaction).where(handed_in.c.ended).distinct()
    found = connection.execute(query).scalars().all()
    return [
        each
        for each in found
        if deals.load(connection, each) is not None and not deals.has_ended(connection, each)
    ]


def is_open(exchange: Exchange) -> bool:
    return exchange.database.run(history.mode) is history.Mode.OPEN


def ended_at(proof: Proof) -> tuple[datetime, bool]:
    """In this order nothing depends on a deal that comes later."""
    return proof.receipt.ended_at, proof.receipt.outcome is not Outcome.COMMITTED
