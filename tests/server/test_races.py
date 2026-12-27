"""Requests that arrive at the same moment.

Whatever the order, there is one winner.

Each race runs several times, because the winner depends on luck.
"""

from collections import Counter
from collections.abc import Iterable
from datetime import timedelta
import threading
import time
from typing import Any, Literal

import httpx2
import pytest

from tests.server import helpers
from tests.server.helpers import ORDER, Answer, Trader, World
from transactor.protocol import base
from transactor.protocol.ids import TemplateName
from transactor.protocol.statements import StatementKind
from transactor.server.operations import catalog
from transactor.server.storage import log

ROUNDS = range(6)


def outcomes(answers: Iterable[Answer]) -> Counter[str]:
    """The new state after each request, or why it was refused."""
    return Counter(
        answer.json()["state"] if answer.is_success else helpers.problem(answer)
        for answer in answers
    )


def test_withdraw_against_commit(world: World) -> None:
    for number in ROUNDS:
        atlas, nova = (
            world.buyer(f"atlas{number}"),
            world.seller(f"nova{number}"),
        )
        deal = world.accepted(atlas, nova)
        found = outcomes(
            helpers.together(
                lambda: atlas.commit(deal), lambda: nova.withdraw(deal)
            )
        )
        assert found in (
            Counter({"committing": 1, "wrong-state": 1}),
            Counter({"cancelled": 1, "wrong-state": 1}),
        )
        held = {"committing": "1350", "cancelled": "0"}[atlas.state(deal)]
        assert atlas.balance("budget-eur") == ("5000", held)


def test_a_replacement_against_the_commit_of_the_old_deal(world: World) -> None:
    """Nobody buys twice by accident."""
    for number in ROUNDS:
        atlas, nova = (
            world.buyer(f"atlas{number}"),
            world.seller(f"nova{number}"),
        )
        old = world.accepted(atlas, nova)
        new = atlas.order(
            nova, link={"kind": "replaces", "transaction": old["id"]}
        )
        helpers.together(lambda: atlas.commit(old), lambda: atlas.propose(new))
        assert (atlas.state(old), atlas.state(new)) in {
            ("committing", "draft"),
            ("cancelled", "proposed"),
        }


def test_two_replacements_of_one_offer(atlas: Trader, nova: Trader) -> None:
    for _ in ROUNDS:
        old = atlas.order(nova, quantity="1")
        helpers.ok(atlas.propose(old))
        link = {"kind": "replaces", "transaction": old["id"]}
        new = [atlas.order(nova, quantity="2", link=link) for _ in range(2)]
        found = outcomes(
            helpers.together(*(lambda d=deal: atlas.propose(d) for deal in new))
        )
        assert found == Counter(
            {"proposed": 1, "linked-deal-does-not-allow-it": 1}
        )


def test_many_commits_for_the_same_stock(world: World) -> None:
    nova = world.seller(sensors="100")
    buyers = [world.buyer(f"atlas{number}") for number in range(6)]
    limits = [{"asset": "EUR", "per_deal": "9000", "per_period": "9000"}]
    nova.owner.give_mandate(nova, limits=limits)
    accepted = [(buyer, world.accepted(buyer, nova)) for buyer in buyers]
    found = outcomes(
        helpers.together(
            *(lambda b=b, d=deal: b.commit(d) for b, deal in accepted)
        )
    )
    assert found == Counter({"committing": 2, "cancelled": 4})
    assert nova.balance("sensor") == ("100", "100")


def test_many_proposals_for_the_same_limit(world: World) -> None:
    nova = world.seller(sensors="1000")
    for number in ROUNDS:
        atlas = world.buyer(f"atlas{number}")
        orders = [atlas.order(nova) for _ in range(5)]
        found = outcomes(
            helpers.together(
                *(lambda d=deal: atlas.propose(d) for deal in orders)
            )
        )
        assert found == Counter({"proposed": 2, "mandate-does-not-allow-it": 3})


def test_two_agents_that_order_from_each_other(world: World) -> None:
    """Each deal locks both agents.

    The fixed order keeps them from blocking each other.
    """
    one, two = world.seller("one"), world.seller("two")
    deals = [
        (a, b, a.order(b, quantity="1"))
        for a, b in ((one, two), (two, one))
        for _ in range(4)
    ]
    for a, _, deal in deals:
        helpers.ok(a.propose(deal))
    found = outcomes(
        helpers.together(
            *(lambda b=b, d=deal: b.accept(d) for _, b, deal in deals)
        )
    )
    assert found == Counter({"accepted": 8})


def test_two_ways_to_empty_the_same_escrow(
    world: World, atlas: Trader, nova: Trader
) -> None:
    for _ in ROUNDS:
        deadline = world.clock.now + timedelta(minutes=1)
        terms = {"credits": "50", "deadline": base.write_time(deadline)}
        deal = helpers.ok(
            atlas.draft("paid-work", terms, others={"seller": nova.id})
        ).json()
        for step in (atlas.propose, nova.accept, atlas.commit):
            helpers.ok(step(deal))
        world.clock.advance(timedelta(minutes=1))
        link = {"kind": "follows", "transaction": deal["id"]}
        unlocks = [
            helpers.ok(
                atlas.draft(
                    "unlock-work", {"credits": "50", "to": to}, link=link
                )
            ).json()
            for to in ("buyer", "seller")
        ]
        for unlock in unlocks:
            helpers.ok(atlas.propose(unlock))
        found = outcomes(
            helpers.together(
                *(lambda d=unlock: atlas.commit(d) for unlock in unlocks)
            )
        )
        assert found == Counter({"committed": 1, "cancelled": 1})
    total = sum(int(agent.balance("credits")[0]) for agent in (atlas, nova))
    assert total == 500


def test_two_ways_to_close_a_listing(nova: Trader) -> None:
    for _ in ROUNDS:
        listing = helpers.ok(nova.draft("listing", {"item": "sensor"})).json()
        helpers.ok(nova.propose(listing))
        helpers.ok(nova.commit(listing))
        link = {"kind": "reverses", "transaction": listing["id"]}
        closes = [
            helpers.ok(
                nova.draft("close-listing", {"item": "sensor"}, link=link)
            ).json()
            for _ in range(2)
        ]
        for close in closes:
            helpers.ok(nova.propose(close))
        found = outcomes(
            helpers.together(
                *(lambda d=close: nova.commit(d) for close in closes)
            )
        )
        assert found == Counter({"committed": 1, "cancelled": 1})


@pytest.mark.parametrize("item", ["key", "mandate"])
def test_a_revocation_against_a_commit(
    world: World, item: Literal["key", "mandate"]
) -> None:
    for number in ROUNDS:
        atlas, nova = (
            world.buyer(f"atlas{number}"),
            world.seller(f"nova{number}"),
        )
        deal, waiting = (
            world.accepted(atlas, nova),
            atlas.order(nova, quantity="1"),
        )
        helpers.ok(atlas.propose(waiting))
        revoked, _, _ = helpers.together(
            lambda: nova.owner.revoke(nova, item),
            lambda: atlas.commit(deal),
            lambda: nova.accept(waiting),
        )
        helpers.ok(revoked)
        assert atlas.state(deal) in {"committing", "cancelled"}
        # The acceptance came first and was cancelled, or came too late.
        assert atlas.state(waiting) in {"cancelled", "proposed"}


def test_disabling_a_template_against_everything(
    world: World, nova: Trader
) -> None:
    buyers = [world.buyer(f"atlas{number}") for number in range(4)]
    deals = [(buyer, buyer.order(nova, quantity="1")) for buyer in buyers]
    helpers.ok(buyers[0].propose(deals[0][1]))

    def disable() -> Answer:
        catalog.disable(world.exchange, TemplateName("purchase-order"), 1)
        return httpx2.Response(200)

    helpers.together(
        disable,
        *(lambda b=buyer, d=deal: b.propose(d) for buyer, deal in deals),
        *(
            lambda b=buyer: b.draft(
                "purchase-order", ORDER, others={"seller": nova.id}
            )
            for buyer in buyers
        ),
    )
    for buyer in buyers:
        assert {
            deal["state"] for deal in buyer.get("/transactions")["items"]
        } == {"cancelled"}


def test_the_same_request_many_times(
    world: World, atlas: Trader, nova: Trader
) -> None:
    others = {"seller": nova.id}
    for number in ROUNDS:
        request = f"same{number}"
        drafts = helpers.together(
            *(
                lambda: atlas.draft(
                    "purchase-order",
                    ORDER | {"quantity": "1"},
                    request=request,
                    others=others,
                ),
            )
            * 4
        )
        assert len({helpers.ok(draft).json()["id"] for draft in drafts}) == 1
        deal = drafts[0].json()
        path = f"/transactions/{deal['id']}/statements"
        body = atlas.statement(deal, StatementKind.PROPOSE)
        before = world.exchange.database.run(log.verify).position
        assert outcomes(
            helpers.together(*(lambda: atlas.post(path, body),) * 4)
        ) == {"proposed": 4}
        assert world.exchange.database.run(log.verify).position == before + 1
    helpers.together(
        *(lambda: nova.owner.issue("sensor", "5", request="stock"),) * 4
    )
    assert nova.balance("sensor")[0] == "105"


def test_agents_of_one_company_share_its_stock(world: World) -> None:
    """No agent is in two of these deals, so only accounts are shared."""
    for number in ROUNDS:
        owner = world.principal(f"factory{number}")
        helpers.ok(owner.issue("sensor", "50"))
        # Creating this account would make the deals wait for each other.
        helpers.ok(owner.issue("sensor", "1", account="sold"))
        deals: list[tuple[Trader, Any]] = []
        for name in ("a", "b", "c"):
            buyer = world.buyer(f"atlas{number}{name}")
            seller = world.trader(f"nova{number}{name}", owner=owner)
            deals.append((buyer, world.accepted(buyer, seller)))
        found = outcomes(
            helpers.together(
                *(lambda b=buyer, d=deal: b.commit(d) for buyer, deal in deals)
            )
        )
        assert found == Counter({"committing": 1, "cancelled": 2})


def test_unrelated_deals_share_only_the_log(world: World) -> None:
    traders = [world.trader(f"nova{number}") for number in range(8)]
    listings = [
        (trader, helpers.ok(trader.draft("listing", {"item": "sensor"})).json())
        for trader in traders
    ]
    for answer in helpers.together(
        *(lambda t=t, d=deal: t.propose(d) for t, deal in listings)
    ):
        helpers.ok(answer)
    for answer in helpers.together(
        *(lambda t=t, d=deal: t.commit(d) for t, deal in listings)
    ):
        helpers.ok(answer)


def test_nobody_can_hold_up_a_revocation(world: World, nova: Trader) -> None:
    """Strangers keep sending offers while the owner revokes the key."""
    strangers = [world.buyer(f"atlas{number}") for number in range(5)]
    stop = threading.Event()

    def pester(stranger: Trader) -> Answer:
        answer = stranger.get("/agents")
        while not stop.is_set():
            answer = stranger.propose(stranger.order(nova, quantity="1"))
        return answer

    def revoke() -> Answer:
        time.sleep(0.5)
        started = time.monotonic()
        answer = nova.owner.revoke(nova, "key")
        stop.set()
        assert time.monotonic() - started < 2
        return answer

    *_, revoked = helpers.together(
        *(lambda s=stranger: pester(s) for stranger in strangers), revoke
    )
    helpers.ok(revoked)


def test_the_cap_on_open_deals_holds(
    world: World, atlas: Trader, nova: Trader
) -> None:
    object.__setattr__(world.exchange, "open_deals_per_agent", 3)
    others = {"seller": nova.id}
    answers = helpers.together(
        *(
            lambda r=f"r{n}": atlas.draft(
                "purchase-order", ORDER, request=r, others=others
            )
            for n in range(10)
        )
    )
    assert outcomes(answers) == Counter({"draft": 3, "too-many-open": 7})


def test_the_log_can_be_checked_while_it_grows(world: World) -> None:
    trader, stop = world.trader("nova"), threading.Event()

    def write() -> Answer:
        answer = trader.owner.issue("sensor", "1")
        while not stop.is_set():
            answer = trader.owner.issue("sensor", "1")
        return answer

    def check() -> Answer:
        try:
            for _ in range(40):
                world.exchange.database.run(log.verify)
        finally:
            stop.set()
        return trader.send("GET", "/balances")

    helpers.together(write, write, check)
