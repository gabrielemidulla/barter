"""The production setup, from the first start through every disaster.

These are the disasters that it has to survive.
Runs only when asked for, because it needs two images and several minutes:

docker build -t transactor:rehearsal .
docker build -t transactor-postgres:rehearsal infrastructure/production/postgres
uv run pytest -m end_to_end -s
"""

from collections.abc import Iterator
from pathlib import Path
import ssl
import time

import httpx2
from pydantic import JsonValue
import pytest

from tests.connector.helpers import ORDER
from tests.end_to_end import helpers
from tests.end_to_end.helpers import Machine, Owner
from transactor.connector.agent import Agent
from transactor.protocol.amounts import Amount
from transactor.protocol.api import ChangeAsset, RequestId
from transactor.protocol.changes import ChangeUnits, GiveMandate
from transactor.protocol.ids import (
    AccountName,
    AssetName,
    RoleName,
    TemplateName,
    TransactionId,
)

pytestmark = [pytest.mark.end_to_end, pytest.mark.timeout(1500)]
MANDATE: dict[str, JsonValue] = {
    "templates": ["purchase-order", "refund"],
    "limits": [{"asset": "EUR", "per_deal": "1500", "per_period": "3000"}],
    "period": "month",
    "expires_at": "2099-01-01T00:00:00.000000Z",
}
_STARTED = time.monotonic()


def _say(text: str) -> None:
    print(f"[{time.monotonic() - _STARTED:5.0f} s] {text}")


@pytest.fixture
def machines(tmp_path: Path) -> Iterator[tuple[Machine, Machine]]:
    first, second = helpers.make_machines(tmp_path)
    try:
        helpers.start_helpers(tmp_path)
        yield first, second
    finally:
        for machine in (first, second):
            logs = machine.compose(
                "--profile", "*", "logs", "--timestamps", "--no-color"
            )
            (tmp_path / f"{machine.name}.log").write_text(logs)
        for machine in (first, second):
            machine.configure(COMPOSE_PROFILES="main,copy,operator")
            machine.compose("down", "--volumes", "--timeout", "1")
        helpers.helpers(tmp_path, "down", "--volumes", "--timeout", "1")


class Market:
    """A buyer and a seller with their owners.

    They are on the machine that runs the exchange.
    """

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self.deals: list[TransactionId] = []
        self.buyer: Agent
        self.seller: Agent

    def join(self, trust: ssl.SSLContext) -> None:
        buyer, seller = Owner("buyer", trust), Owner("seller", trust)
        buyer.join(self._folder / "buyer", "atlas")
        seller.join(self._folder / "seller", "nova")
        self.connect(trust)
        for owner, agent, asset, quantity in (
            (buyer, self.buyer, "budget-eur", "5000"),
            (seller, self.seller, "sensor", "99"),
        ):
            units = ChangeAsset(
                request=RequestId("start"),
                change="issue",
                asset=AssetName(asset),
                quantity=Amount(quantity),
                account=AccountName("main"),
            )
            owner.change(ChangeUnits(units=units))
            owner.change(GiveMandate(agent=agent.me.id, mandate=MANDATE))

    def connect(self, trust: ssl.SSLContext) -> None:
        self.buyer = helpers.open_connector(self._folder / "buyer", trust)
        self.seller = helpers.open_connector(self._folder / "seller", trust)

    def order(self) -> TransactionId:
        """One sensor, committed by the buyer.

        Does not wait until it is carried out.
        """
        offer = self.buyer.create(
            RequestId(f"order-{len(self.deals)}"),
            TemplateName("purchase-order"),
            ORDER | {"quantity": "1"},
            {RoleName("seller"): self.seller.me.id},
        )
        deal = offer.transaction
        self.deals.append(deal)
        self.buyer.propose(deal, offer.hash)
        self.seller.accept(deal, self.seller.look(deal).hash)
        self.buyer.commit(deal, offer.hash, wait_seconds=0)
        return deal

    def state(self, deal: TransactionId) -> str:
        return self.buyer.look(deal).state

    def wait_for(self, deal: TransactionId) -> None:
        helpers.wait_until(
            f"{deal} commits", lambda: self.state(deal) == "committed", 90
        )


def _calls() -> int:
    """How often the pretend services did something."""
    addresses = [
        f"http://localhost:18001/{name}/happened"
        for name in ("payments", "fulfilment")
    ]
    return sum(httpx2.get(address).json() for address in addresses)


def _start(one: Machine, two: Machine) -> None:
    _say("Start the main machine and its second copy")
    one.configure(COMPOSE_PROFILES="main")
    one.compose("up", "--detach", "--wait", "--wait-timeout", "240", "postgres")
    two.configure(COMPOSE_PROFILES="copy", COPY_OF="postgres-one")
    two.compose("up", "--detach", "--wait", "--wait-timeout", "120")
    one.compose(
        "up",
        "--detach",
        "--wait",
        "--wait-timeout",
        "240",
        "migrate",
        "api",
        "caddy",
    )
    one.operate("publish")
    one.operate(
        "add-principal", "--operator", "00000000-0000-4000-8000-000000000001"
    )
    for number in (2, 3):
        one.operate(
            "add-principal", f"00000000-0000-4000-8000-00000000000{number}"
        )
    one.compose("up", "--detach")


def _trade(one: Machine, market: Market) -> None:
    _say("Trade")
    market.join(one.trust())
    kept = market.order()
    market.wait_for(kept)
    market.buyer.receipt(kept)
    helpers.wait_until("numbers", lambda: one.number("transactor_open") == 1)
    helpers.wait_until(
        "a backup",
        lambda: one.number("transactor_backup_age_seconds") is not None,
    )
    assert one.number("transactor_archive_failing") == 0
    helpers.wait_until(
        "traces of the deal",
        lambda: one.traces(f'{{span.transaction="{kept}"}}') > 1,
    )


def _lose_the_copy(one: Machine, two: Machine, market: Market) -> None:
    _say("The second copy goes away: nothing is sent until it is back")
    two.compose("stop", "postgres")
    calls = _calls()
    waiting = market.order()
    helpers.wait_until("the alert", lambda: "SecondCopyMissing" in one.firing())
    assert market.state(waiting) == "committing"
    assert _calls() == calls
    two.compose("start", "postgres")
    market.wait_for(waiting)
    helpers.wait_until(
        "no alert", lambda: "SecondCopyMissing" not in one.firing()
    )


def _lose_the_main_machine(one: Machine, two: Machine, market: Market) -> None:
    _say(
        "The main machine dies in the middle of a deal: the second one takes"
        " over"
    )
    halfway = market.order()
    one.compose("kill")
    two.compose(
        "exec", "-T", "postgres", "gosu", "postgres", "pg_ctl", "promote"
    )
    two.configure(COMPOSE_PROFILES="main")
    two.compose(
        "up", "--detach", "--wait", "--wait-timeout", "240", "api", "caddy"
    )
    two.compose("up", "--detach")
    market.connect(two.trust())
    with pytest.raises(Exception, match="restored"):
        market.order()
    helpers.wait_until("the alert", lambda: "ExchangeClosed" in two.firing())

    _say("The dead machine comes back as the new second copy")
    one.configure(COMPOSE_PROFILES="main")
    one.compose("down")
    one.compose("down", "--volumes")
    one.configure(COMPOSE_PROFILES="copy", COPY_OF="postgres-two")
    one.compose("up", "--detach", "--wait", "--wait-timeout", "120")
    two.operate("recover", "start")
    market.buyer.hand_in()
    print(two.operate("recover", "status"))
    print(two.operate("recover", "finish"))
    market.wait_for(halfway)
    market.wait_for(market.order())
    two.operate("check-log")


def _lose_everything(one: Machine, two: Machine, market: Market) -> None:
    _say("Both machines are lost: restore the backup")
    helpers.wait_until(
        "a backup",
        lambda: two.number("transactor_backup_age_seconds") is not None,
    )
    lost = market.order()
    market.wait_for(lost)
    market.buyer.receipt(lost)
    calls = _calls()
    for machine in (one, two):
        machine.compose("kill")
        machine.compose("down")
    for machine in (one, two):
        machine.compose("down", "--volumes")
    two.compose("run", "--rm", "-T", "postgres", "restore")
    two.compose(
        "up", "--detach", "--wait", "--wait-timeout", "240", "api", "caddy"
    )
    two.compose("up", "--detach")
    one.compose("up", "--detach", "--wait", "--wait-timeout", "120")
    market.connect(two.trust())
    with pytest.raises(Exception, match=r"nothing here|not"):
        market.buyer.look(lost)
    two.operate("recover", "start")
    assert market.buyer.hand_in() >= 1
    print(two.operate("recover", "status"))
    print(two.operate("recover", "finish"))
    for deal in market.deals:
        assert market.state(deal) == "committed"
    assert _calls() == calls
    market.wait_for(market.order())
    two.operate("check-log")


def test_every_disaster(
    machines: tuple[Machine, Machine], tmp_path: Path
) -> None:
    one, two = machines
    market = Market(tmp_path)
    _start(one, two)
    _trade(one, market)
    _lose_the_copy(one, two, market)
    _lose_the_main_machine(one, two, market)
    _lose_everything(one, two, market)
    _say("Everything survived")
