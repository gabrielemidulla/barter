"""The dealer, the investors and the measure of trading.yaml."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
import math
from random import Random
from typing import Any, Literal

from pydantic import JsonValue

from transactor.protocol.amounts import Amount
from transactor.protocol.ids import AssetId, AssetName, RoleName
from transactor.simulation import measures
from transactor.simulation.agents.trader import Trader
from transactor.simulation.engine import (
    OPERATOR,
    START,
    Participant,
    Simulation,
)
from transactor.templates.trade import Trade

SHARE = AssetId.of(OPERATOR, AssetName("share"))
CREDITS = AssetId.of(OPERATOR, AssetName("credits"))
_DAY = timedelta(days=1)


def prices(world: Mapping[str, Any], days: int) -> list[float]:
    """The price on each day so far. The same seed gives the same prices."""
    random = Random(f"{world['seed']}/price")  # noqa: S311
    found = [float(world["price"])]
    for _ in range(days):
        change = random.gauss(world["growth"], world["volatility"])
        found.append(found[-1] * math.exp(change))
    return found


def _today(me: Participant) -> int:
    return (me.clock.now - START) // _DAY


def _asset(units: list[dict[str, str]]) -> tuple[str, Decimal]:
    [only] = units
    return only["asset"], Decimal(only["quantity"])


@dataclass
class Dealer(Trader):
    """Buys and sells at the price of the day, and keeps a fee."""

    def act(self, me: Participant) -> timedelta:
        """Answers every offer."""
        price = prices(me.world, _today(me))[-1]
        for deal in self.offers(me):
            terms = deal.written_by_parties.terms
            asset, given = _asset(terms["proposer_gives"])
            _, taken = _asset(terms["partner_gives"])
            is_share = asset == SHARE
            gets = float(given) * (price if is_share else 1)
            gives = float(taken) * (1 if is_share else price)
            if gives <= gets * (1 - me.world["fee"]) * 1.0001:  # Rounding.
                self.accept(me, deal)
            else:
                self.reject(me, deal, None)
        return timedelta(hours=1)


@dataclass(kw_only=True)
class Investor(Trader):
    """Has either only credits or only shares, and swaps all of them.

    Attributes:
        strategy: `keep` buys once. `buy-low` buys below the average of the last
            days and sells above it. `follow` does the opposite.
        days: How many days the average covers.
        margin: How far from the average the price has to be.
    """

    strategy: Literal["keep", "buy-low", "follow"]
    days: int = 10
    margin: float = 0.02

    def act(self, me: Participant) -> timedelta:
        """Looks at the price twice a day."""
        self.finish(me)
        if self.started:
            return timedelta(hours=2)
        known = prices(me.world, _today(me))
        has = {row.asset: row.total.value for row in me.agent.balances()}
        shares = has.get(SHARE, Decimal(0))
        credits_left = has.get(CREDITS, Decimal(0))
        wanted = self._wants_shares(known)
        if wanted is True and credits_left >= 1:
            self._swap(me, CREDITS, credits_left, SHARE, 1 / known[-1])
        elif wanted is False and shares > 0:
            self._swap(me, SHARE, shares, CREDITS, known[-1])
        return timedelta(hours=12)

    def _wants_shares(self, known: list[float]) -> bool | None:
        if self.strategy == "keep":
            return True
        recent = known[-self.days :]
        distance = known[-1] / (sum(recent) / len(recent)) - 1
        if abs(distance) < self.margin:
            return None
        return (distance < 0) == (self.strategy == "buy-low")

    def _swap(
        self,
        me: Participant,
        gives: AssetId,
        quantity: Decimal,
        gets: AssetId,
        rate: float,
    ) -> None:
        taken = quantity * Decimal(rate * (1 - me.world["fee"]))
        dealer = next(
            each.id for each in me.agent.agents() if each.name == "dealer"
        )
        terms: dict[str, JsonValue] = {
            "proposer_gives": [{"asset": gives, "quantity": str(quantity)}],
            "partner_gives": [
                {
                    "asset": gets,
                    "quantity": str(Amount(taken.quantize(Decimal("0.0001")))),
                }
            ],
        }
        self.start(
            me, me.create(Trade.name, terms, {RoleName("partner"): dealer})
        )


def wealth(simulation: Simulation) -> Mapping[str, float]:
    """What each investor owns in the end, in credits."""
    days = (simulation.clock.now - START) // _DAY
    price = prices(simulation.world, days)[-1]
    has = measures.balances(simulation)
    return {"price.last": price} | {
        f"wealth.{each.name}": has.get(f"{each.name}.credits", 0)
        + has.get(f"{each.name}.share", 0) * price
        for each in simulation.participants
        if each.name != "dealer"
    }
