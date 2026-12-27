"""Loads the accounts a decision needs, and saves what the core made of them."""

from collections.abc import Iterable
from datetime import datetime
import json

from pydantic import JsonValue, TypeAdapter
from sqlalchemy import Connection, Row, insert, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as upsert

from transactor.core.deal import Deal
from transactor.core.ledger import (
    AccountId,
    AssetId,
    Balance,
    Change,
    Hold,
    Issue,
    Ledger,
    Release,
    Remove,
    Transfer,
)
from transactor.protocol import canonical
from transactor.protocol.amounts import ZERO
from transactor.protocol.canonical import Digest, Salt
from transactor.protocol.ids import PrincipalId, TransactionId
from transactor.server.storage import tables

type Slot = tuple[AccountId, AssetId]

_CHANGE = TypeAdapter[Change](Change)
_KINDS = {
    kind.__name__.lower(): TypeAdapter[Change](kind)
    for kind in (Issue, Remove, Hold, Release, Transfer)
}


def slots_of(deal: Deal) -> set[Slot]:
    """Every account that this deal reads or changes."""
    slots = {(item.account, item.asset) for item in deal.plan.conditions}
    for hold in deal.plan.holds:
        slots |= {(hold.source, hold.asset), (hold.target, hold.asset)}
    return slots


def load(
    connection: Connection, slots: Iterable[Slot], *, lock: bool
) -> Ledger:
    """With `lock`, nobody else can change these accounts until we are done."""
    wanted = sorted({_key(slot) for slot in slots})
    if not wanted:
        return Ledger()
    if lock:
        # An account that does not exist yet cannot be locked, so create it
        # empty. Sorting makes everyone lock in the same order.
        connection.execute(
            upsert(tables.balances)
            .values(
                [
                    dict(
                        zip(
                            ("owner", "account", "issuer", "asset"),
                            key,
                            strict=True,
                        )
                    )
                    | {"total": ZERO, "held": ZERO}
                    for key in wanted
                ]
            )
            .on_conflict_do_nothing()
        )
    columns = (
        tables.balances.c.owner,
        tables.balances.c.account,
        tables.balances.c.issuer,
        tables.balances.c.asset,
    )
    query = (
        select(tables.balances)
        .where(tuple_(*columns).in_(wanted))
        .order_by(*columns)
    )
    if lock:
        query = query.with_for_update()
    rows = connection.execute(query)
    return Ledger({slot_of(row): Balance(row.total, row.held) for row in rows})


def save(connection: Connection, before: Ledger, after: Ledger) -> None:
    """Write the balances that differ between `before` and `after`.

    Raises:
        RuntimeError: A changed account was not locked, so it has no row.
    """
    for (account, asset), balance in after.balances.items():
        if before.balance(account, asset) != balance:
            done = connection.execute(
                update(tables.balances)
                .where(
                    tables.balances.c.owner == str(account.owner),
                    tables.balances.c.account == account.name,
                    tables.balances.c.issuer == asset.issuer,
                    tables.balances.c.asset == asset.name,
                )
                .values(total=balance.total, held=balance.held)
            )
            if done.rowcount != 1:
                raise RuntimeError(
                    "an account was changed without being locked first"
                )


def lock_issued(
    connection: Connection, asset: AssetId, ledger: Ledger
) -> Ledger:
    """Add how much of this asset exists, and lock it.

    Only needed to issue or remove units.
    """
    connection.execute(
        upsert(tables.assets)
        .values(issuer=asset.issuer, asset=asset.name, issued=ZERO)
        .on_conflict_do_nothing()
    )
    issued = connection.execute(
        select(tables.assets.c.issued)
        .where(
            tables.assets.c.issuer == asset.issuer,
            tables.assets.c.asset == asset.name,
        )
        .with_for_update()
    ).scalar_one()
    return Ledger(ledger.balances, {asset: issued})  # pyright: ignore[reportUnhashable]


def save_issued(connection: Connection, asset: AssetId, ledger: Ledger) -> None:
    """Write how much of this asset now exists."""
    connection.execute(
        update(tables.assets)
        .where(
            tables.assets.c.issuer == asset.issuer,
            tables.assets.c.asset == asset.name,
        )
        .values(issued=ledger.issued[asset])
    )


def hash_changes(changes: tuple[Change, ...], salt: Salt) -> Digest:
    """The hash of the changes, which the permanent log keeps.

    This way, the readable movements can be deleted.
    """
    return canonical.salted_digest(
        "transactor.movements.v1", _write(changes), salt
    )


def _write(changes: tuple[Change, ...]) -> list[JsonValue]:
    return [
        {
            "kind": type(change).__name__.lower(),
            **_CHANGE.dump_python(change, mode="json"),
        }
        for change in changes
    ]


def read_changes(text: str) -> tuple[Change, ...]:
    """What `save_movements` wrote."""
    return tuple(
        _KINDS[item.pop("kind")].validate_python(item)
        for item in json.loads(text)
    )


def save_movements(
    connection: Connection,
    log_position: int,
    at: datetime,
    changes: tuple[Change, ...],
    *,
    salt: Salt,
    transaction: TransactionId | None = None,
) -> None:
    """Keep the readable changes that belong to a log entry."""
    connection.execute(
        insert(tables.movements).values(
            log_position=log_position,
            at=at,
            transaction=transaction,
            changes=canonical.canonical_json(_write(changes)).decode(),
            salt=salt,
        )
    )


def slot_of(row: Row[tuple[object, ...]]) -> Slot:
    """The account and asset that a row of `balances` is about."""
    owner = row.owner
    kind = TransactionId if owner.startswith("txn_") else PrincipalId
    return (
        AccountId(owner=kind(owner), name=row.account),
        AssetId(issuer=row.issuer, name=row.asset),
    )


def _key(slot: Slot) -> tuple[str, str, str, str]:
    account, asset = slot
    return (
        str(account.owner),
        str(account.name),
        str(asset.issuer),
        str(asset.name),
    )
