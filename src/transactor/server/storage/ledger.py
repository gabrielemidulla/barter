"""Loads the accounts a decision needs, and saves what the core made of them."""

import json
from collections.abc import Iterable
from datetime import datetime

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
from transactor.protocol.amounts import ZERO
from transactor.protocol.canonical import Digest, Salt, canonical_json, salted_digest
from transactor.protocol.ids import PrincipalId, TransactionId
from transactor.server.storage.tables import assets, balances, movements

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


def load(connection: Connection, slots: Iterable[Slot], *, lock: bool) -> Ledger:
    """With `lock`, nobody else can change these accounts until we are done."""
    wanted = sorted({_key(slot) for slot in slots})
    if not wanted:
        return Ledger()
    if lock:
        # An account that does not exist yet cannot be locked, so create it empty.
        # Sorting makes everyone lock in the same order.
        connection.execute(
            upsert(balances)
            .values(
                [
                    dict(zip(("owner", "account", "issuer", "asset"), key, strict=True))
                    | {"total": ZERO, "held": ZERO}
                    for key in wanted
                ]
            )
            .on_conflict_do_nothing()
        )
    columns = (balances.c.owner, balances.c.account, balances.c.issuer, balances.c.asset)
    query = select(balances).where(tuple_(*columns).in_(wanted)).order_by(*columns)
    if lock:
        query = query.with_for_update()
    rows = connection.execute(query)
    return Ledger({slot(row): Balance(row.total, row.held) for row in rows})


def save(connection: Connection, before: Ledger, after: Ledger) -> None:
    for (account, asset), balance in after.balances.items():
        if before.balance(account, asset) != balance:
            done = connection.execute(
                update(balances)
                .where(
                    balances.c.owner == str(account.owner),
                    balances.c.account == account.name,
                    balances.c.issuer == asset.issuer,
                    balances.c.asset == asset.name,
                )
                .values(total=balance.total, held=balance.held)
            )
            if done.rowcount != 1:
                raise RuntimeError("an account was changed without being locked first")


def lock_issued(connection: Connection, asset: AssetId, ledger: Ledger) -> Ledger:
    """Add how much of this asset exists. Only needed to issue or remove units."""
    connection.execute(
        upsert(assets)
        .values(issuer=asset.issuer, asset=asset.name, issued=ZERO)
        .on_conflict_do_nothing()
    )
    issued = connection.execute(
        select(assets.c.issued)
        .where(assets.c.issuer == asset.issuer, assets.c.asset == asset.name)
        .with_for_update()
    ).scalar_one()
    return Ledger(ledger.balances, {asset: issued})  # pyright: ignore[reportUnhashable]


def save_issued(connection: Connection, asset: AssetId, ledger: Ledger) -> None:
    connection.execute(
        update(assets)
        .where(assets.c.issuer == asset.issuer, assets.c.asset == asset.name)
        .values(issued=ledger.issued[asset])
    )


def hash_changes(changes: tuple[Change, ...], salt: Salt) -> Digest:
    """What the permanent log keeps, so the readable movements can be deleted."""
    return salted_digest("transactor.movements.v1", _write(changes), salt)


def _write(changes: tuple[Change, ...]) -> list[JsonValue]:
    return [
        {"kind": type(change).__name__.lower(), **_CHANGE.dump_python(change, mode="json")}
        for change in changes
    ]


def read_changes(text: str) -> tuple[Change, ...]:
    """What `save_movements` wrote."""
    return tuple(_KINDS[item.pop("kind")].validate_python(item) for item in json.loads(text))


def save_movements(
    connection: Connection,
    log_position: int,
    at: datetime,
    changes: tuple[Change, ...],
    *,
    salt: Salt,
    transaction: TransactionId | None = None,
) -> None:
    connection.execute(
        insert(movements).values(
            log_position=log_position,
            at=at,
            transaction=transaction,
            changes=canonical_json(_write(changes)).decode(),
            salt=salt,
        )
    )


def slot(row: Row[tuple[object, ...]]) -> Slot:
    owner = row.owner
    kind = TransactionId if owner.startswith("txn_") else PrincipalId
    return (
        AccountId(owner=kind(owner), name=row.account),
        AssetId(issuer=row.issuer, name=row.asset),
    )


def _key(slot: Slot) -> tuple[str, str, str, str]:
    account, asset = slot
    return str(account.owner), str(account.name), str(asset.issuer), str(asset.name)
