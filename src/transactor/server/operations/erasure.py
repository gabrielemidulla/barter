"""Erases personal data.

By itself when nobody needs it any more, or when an operator asks.
"""

from datetime import datetime, timedelta

from pydantic import JsonValue
from sqlalchemy import Connection, select
import structlog

from transactor.core import erasure
from transactor.core.mandates import Period
from transactor.core.states import Cancelled, Committed, RolledBack, Transaction
from transactor.protocol.envelope import LinkKind
from transactor.protocol.ids import PrincipalId, TransactionId
from transactor.server import errors
from transactor.server.errors import ProblemError
from transactor.server.exchange import Exchange
from transactor.server.storage import deals, erasures, log, messages, tables

_AT_ONCE = 1000
# Long enough for an agent that repeats a request after a restart.
_KEEP_DRAFTS = timedelta(days=7)
_log = structlog.stdlib.get_logger()


def erase(
    exchange: Exchange, transaction: TransactionId, *, early: bool = False
) -> None:
    """Delete everything readable about one deal that has ended.

    `early` is for a deal that could still be refunded. After this it no longer
    can.
    """

    def work(connection: Connection) -> None:
        state = deals.lock(connection, transaction)
        if state is None:
            if erasures.is_erased(connection, transaction):
                return
            raise errors.not_found()
        now = exchange.clock()
        until = _needed_until(connection, state)
        still_needed = until is None or now < until
        if still_needed and not early:
            title = (
                "This deal can still be refunded. Erase it early only if the"
                " law requires it."
            )
            raise ProblemError(409, "still-needed", title)
        if still_needed and _refunds_a_known_deal(connection, state):
            title = "This is a refund. Erase the deal that it refunds first."
            raise ProblemError(409, "still-needed", title)
        _erase(connection, transaction, now, early=still_needed)

    exchange.database.run(work)
    exchange.confirm()


def erase_due(exchange: Exchange) -> int:
    """Erase what nobody needs any more.

    Messages, discarded drafts, and deals with personal data. Also deals that a
    restored backup brought back, and that have ended by now.

    Returns:
        How many deals were erased.
    """
    before = exchange.clock() - (exchange.erase_after or timedelta(0))

    def work(connection: Connection, transaction: TransactionId) -> bool:
        state = deals.lock(connection, transaction)
        if state is None:
            return False
        if erasures.is_erased(connection, transaction):
            _erase(connection, transaction, exchange.clock(), early=False)
            return True
        try:
            until = _needed_until(connection, state)
        except ProblemError:
            # Someone may still need it. Look again tomorrow.
            until = exchange.clock() + timedelta(days=1)
        if until is None or until > before:
            erasures.put_off(connection, transaction, until)
            return False
        _erase(connection, transaction, exchange.clock(), early=False)
        return True

    def find(connection: Connection) -> list[TransactionId]:
        unfinished = [
            each
            for each in erasures.not_done(connection)
            if deals.has_ended(connection, each)
        ]
        if exchange.erase_after is None:
            return unfinished
        return unfinished + erasures.due(connection, before)

    found = exchange.database.run(find)
    done = sum(
        exchange.database.run(
            lambda connection, each=transaction: work(connection, each)
        )
        for transaction in found
    )
    now = exchange.clock()
    no_limit_needs = min(period.start(now) for period in Period)
    exchange.database.run(lambda c: erasures.forget_amounts(c, no_limit_needs))
    exchange.database.run(
        lambda c: messages.delete_before(c, now - exchange.keep_messages)
    )
    drafts_before = now - _KEEP_DRAFTS
    while exchange.database.run(
        lambda c: erasures.delete_drafts(c, drafts_before, _AT_ONCE)
    ):
        pass  # In small parts, so that nobody has to wait for long.
    if done:
        _log.info("erased old deals", count=done)
    return done


def _needed_until(
    connection: Connection, state: Transaction
) -> datetime | None:
    """When the last refund that needs this deal ends.

    None if there is no such limit.
    """
    if not isinstance(state, Committed | Cancelled | RolledBack):
        raise ProblemError(
            409, "not-ended", "Only a deal that has ended can be erased."
        )
    envelope = state.deal.envelope
    if erasures.holds_units(connection, envelope.transaction):
        title = (
            "Something is still in this deal's escrow. It has to be paid out"
            " first."
        )
        raise ProblemError(409, "still-needed", title)
    link = envelope.link
    if _refunds_a_known_deal(connection, state) and link is not None:
        # Without this refund, the same thing could be refunded twice.
        original = deals.load(connection, link.transaction)
        if isinstance(original, Committed):
            ends = erasure.refundable_until(original)
            return None if ends is None else max(ends, state.ended_at)
    return erasure.refundable_until(state)


def _refunds_a_known_deal(connection: Connection, state: Transaction) -> bool:
    link = state.deal.envelope.link
    return (
        isinstance(state, Committed)
        and link is not None
        and link.kind is LinkKind.REVERSES
        and deals.load(connection, link.transaction) is not None
    )


def _erase(
    connection: Connection,
    transaction: TransactionId,
    now: datetime,
    *,
    early: bool,
) -> None:
    erasures.erase_content(connection, transaction, now)
    body: dict[str, JsonValue] = {
        "transaction": transaction,
        "no_longer_refundable": early,
    }
    log.append(connection, log.lock_head(connection), now, "erased", body)


def erase_owner(exchange: Exchange, principal: PrincipalId) -> None:
    """Delete who a principal is, and stop its agents.

    Its deals are erased one by one.
    """
    if principal == exchange.operator:
        raise ProblemError(
            409, "not-allowed", "The operator itself cannot be erased."
        )

    def work(connection: Connection) -> None:
        known = select(tables.principals.c.id).where(
            tables.principals.c.id == principal
        )
        if connection.execute(known).one_or_none() is None:
            raise errors.not_found()
        if erasures.is_needed(connection, principal):
            title = (
                "Its agents still have open deals, or deals with something in"
                " escrow. Revoke their keys to cancel open ones. What is in"
                " escrow has to be paid out first."
            )
            raise ProblemError(409, "still-needed", title)
        erasures.erase_identity(connection, principal)
        head = log.lock_head(connection)
        log.append(
            connection,
            head,
            exchange.clock(),
            "identity-erased",
            {"principal": principal},
        )

    exchange.database.run(work)
    exchange.confirm()
