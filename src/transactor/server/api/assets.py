"""Balances, and the units a principal issues."""

from typing import Annotated

from fastapi import APIRouter

from transactor.protocol.api import BalanceInfo, ChangeAsset
from transactor.server.api.callers import AnyCaller, AStockSystem, TheExchange, strict
from transactor.server.operations import assets

router = APIRouter(tags=["Assets"])


@router.get("/balances")
def balances(exchange: TheExchange, caller: AnyCaller) -> tuple[BalanceInfo, ...]:
    """What the caller's own principal holds."""
    return assets.read_balances(exchange, caller.principal)


@router.post("/assets", status_code=204)
def change(
    exchange: TheExchange,
    issuer: AStockSystem,
    wanted: Annotated[ChangeAsset, strict(ChangeAsset)],
) -> None:
    """For stock systems. The same request ID changes the balance only once.

    An owner confirms each change on the exchange's own page instead.
    """
    assets.change(exchange, issuer, wanted)
