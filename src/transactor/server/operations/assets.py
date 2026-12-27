"""Issue and remove units, and read balances."""

from sqlalchemy import Connection, select

from transactor.core.decisions import Problem
from transactor.core.ledger import (
    AccountId,
    AssetId,
    Change,
    Issue,
    LedgerError,
    NotEnoughError,
    Remove,
)
from transactor.protocol import canonical
from transactor.protocol.amounts import ZERO, Amount
from transactor.protocol.api import BalanceInfo, ChangeAsset, RequestId
from transactor.protocol.ids import PrincipalId
from transactor.server import errors
from transactor.server.exchange import Exchange
from transactor.server.storage import ledger, log, requests, tables


def change(
    exchange: Exchange, issuer: PrincipalId, wanted: ChangeAsset
) -> RequestId:
    """The same request ID changes the balance only once."""
    owner = wanted.owner or issuer
    asset = AssetId(issuer=issuer, name=wanted.asset)
    if issuer not in (owner, exchange.operator):
        # Otherwise anyone could fill someone else's list of balances.
        raise errors.invalid(
            "You can only issue units to yourself. Use a deal to give them"
            " away."
        )
    account = AccountId(owner=owner, name=wanted.account)
    kind = Issue if wanted.change == "issue" else Remove
    item: Change = kind(asset, account, wanted.quantity)

    def work(connection: Connection) -> RequestId:
        body = canonical.digest("transactor.request.v1", wanted)
        marker = f"asset:{exchange.random(8).hex()}"
        if (
            requests.claim(connection, issuer, wanted.request, body, marker)
            != marker
        ):
            return wanted.request
        if (
            connection.execute(
                select(tables.principals).where(tables.principals.c.id == owner)
            ).first()
            is None
        ):
            raise errors.invalid("There is no such principal.")
        before = ledger.load(connection, [(account, asset)], lock=True)
        before = ledger.lock_issued(connection, asset, before)
        try:
            after = before.apply([item])
        except NotEnoughError as error:
            raise errors.refused(Problem.NOT_ENOUGH) from error
        except LedgerError as error:
            raise errors.invalid(
                f"This change is not possible: {error}."
            ) from error
        try:
            Amount.parse(str(after.issued[asset]))
        except ValueError as error:
            raise errors.invalid(
                "There would be too many units of this asset."
            ) from error
        ledger.save(connection, before, after)
        ledger.save_issued(connection, asset, after)

        now, salt = exchange.clock(), exchange.new_salt()
        head = log.append(
            connection,
            log.lock_head(connection, recovering=True),
            now,
            "asset-changed",
            {"issuer": issuer, "movements": ledger.hash_changes((item,), salt)},
        )
        ledger.save_movements(
            connection, head.position, now, (item,), salt=salt
        )
        return wanted.request

    return exchange.database.run(work)


def read_balances(
    exchange: Exchange, principal: PrincipalId
) -> tuple[BalanceInfo, ...]:
    """Everything the principal holds, without empty accounts."""

    def work(connection: Connection) -> tuple[BalanceInfo, ...]:
        rows = connection.execute(
            select(tables.balances)
            .where(
                tables.balances.c.owner == str(principal),
                tables.balances.c.total > ZERO,
            )
            .order_by(
                tables.balances.c.issuer,
                tables.balances.c.asset,
                tables.balances.c.account,
            )
        )
        return tuple(
            BalanceInfo(
                account=row.account,
                issuer=row.issuer,
                asset=row.asset,
                total=row.total,
                held=row.held,
            )
            for row in rows
        )

    return exchange.database.run(work)
