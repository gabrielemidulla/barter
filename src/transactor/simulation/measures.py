"""Turns a finished simulation into numbers.

A measure is a function that takes the simulation and returns numbers by name.
A scenario can add its own.
"""

from collections import Counter, defaultdict
from collections.abc import Mapping

from sqlalchemy import Connection, select

from transactor.core.ledger import MAIN
from transactor.server.storage import tables
from transactor.simulation.engine import OPERATOR, Simulation


def outcomes(simulation: Simulation) -> Mapping[str, float]:
    """How many deals of each kind ended how, such as deals.trade.committed."""

    def work(connection: Connection) -> Counter[str]:
        deals = tables.transactions.c
        return Counter(
            f"deals.{name}.{state}"
            for name, state in connection.execute(
                select(deals.template_name, deals.state)
            )
        )

    return simulation.exchange.database.run(work)


def balances(simulation: Simulation) -> Mapping[str, float]:
    """What each owner has at the end, such as nova.sensor.

    Units of another owner are called name@issuer, those of the operator only
    by their name.
    """
    names = {each.principal: each.name for each in simulation.participants}

    def work(connection: Connection) -> dict[str, float]:
        found: dict[str, float] = {}
        for row in connection.execute(
            select(tables.balances).where(tables.balances.c.account == MAIN)
        ):
            owner = names.get(row.owner)
            if owner is None:
                continue
            issuer = row.asset.issuer
            unit = row.asset.name
            if issuer not in (row.owner, OPERATOR):
                unit = f"{unit}@{names[issuer]}"
            found[f"{owner}.{unit}"] = float(row.total.value)
        return found

    return simulation.exchange.database.run(work)


def policies(simulation: Simulation) -> Mapping[str, float]:
    """What the policies counted, and how many files each agent received."""
    numbers = defaultdict[str, float](float)
    for each in simulation.participants:
        received = len(each.records.inbox)
        for name, number in {**each.numbers, "files": received}.items():
            if number == 0:
                continue
            numbers[f"total.{name}"] += number
            numbers[f"{each.name}.{name}"] += number
    return numbers


ALWAYS = (outcomes, balances, policies)
