"""What a deal said, and who someone is, can be deleted.

The log stays complete.
"""

from datetime import timedelta
from typing import Annotated, Any

import pytest
from sqlalchemy import Connection, select, text

from barter.core import template
from barter.core.template import PERSONAL, Terms
from barter.protocol.ids import TransactionId
from barter.server.errors import ProblemError
from barter.server.operations import erasure, overview
from barter.server.storage import log, tables
from tests.helpers import Refund as SmallRefund
from tests.server import helpers
from tests.server.helpers import Trader, World
from tests.server.test_worker import Shop

MONTH = timedelta(days=31)


@pytest.fixture
def shop(world: World, atlas: Trader, nova: Trader) -> Shop:
    return Shop(world, atlas, nova)


def _done(shop: Shop, quantity: str = "2") -> Any:
    deal = shop.commit(quantity)
    shop.finish()
    return deal


def _erase(shop: Shop, deal: Any, *, early: bool = False) -> None:
    erasure.erase(shop.world.exchange, TransactionId(deal["id"]), early=early)


def _everything(world: World) -> str:
    """All that the database holds, as text."""

    def work(connection: Any) -> str:
        tables = connection.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        ).scalars()
        return "\n".join(
            str(connection.execute(text(f'SELECT * FROM "{table}"')).all())  # noqa: S608
            for table in tables
            if table != "alembic_version"
        )

    return world.exchange.database.run(work)


def test_an_erased_deal_leaves_only_its_trace_in_the_log(shop: Shop) -> None:
    deal = _done(shop)
    salt = deal["content"]["salt"]
    assert salt in _everything(shop.world)
    with pytest.raises(ProblemError, match="still be refunded"):
        _erase(shop, deal)
    shop.world.clock.advance(MONTH)
    _erase(shop, deal)
    _erase(shop, deal)  # Harmless.

    left = _everything(shop.world)
    assert salt not in left
    assert "'payments_1'" not in left
    assert '"payments_1"' not in left
    shop.world.exchange.database.run(log.verify)
    assert (
        helpers.problem(shop.atlas.send("GET", f"/transactions/{deal['id']}"))
        == "erased"
    )
    outsider = shop.world.trader("eve")
    assert (
        helpers.problem(outsider.send("GET", f"/transactions/{deal['id']}"))
        == "not-found"
    )
    assert "erased" in overview.details(
        shop.world.exchange, TransactionId(deal["id"])
    )
    assert shop.nova.balance("sensor") == ("98", "0")


def test_erasing_early_ends_the_right_to_a_refund(shop: Shop) -> None:
    deal = _done(shop)
    _erase(shop, deal, early=True)
    entry = shop.world.exchange.database.run(log.newest)
    assert entry is not None
    assert entry.body == {
        "transaction": deal["id"],
        "no_longer_refundable": True,
    }
    link = {"kind": "reverses", "transaction": deal["id"]}
    terms = {"quantity": "2", "amount": "54"}
    refused = shop.nova.draft(
        "refund", terms, others={"buyer": shop.atlas.id}, link=link
    )
    assert helpers.problem(refused) == "invalid"


def test_a_refund_is_kept_as_long_as_it_prevents_a_second_one(
    shop: Shop,
) -> None:
    deal = _done(shop)
    link = {"kind": "reverses", "transaction": deal["id"]}
    terms = {"quantity": "2", "amount": "54"}
    back = helpers.ok(
        shop.nova.draft(
            "refund", terms, others={"buyer": shop.atlas.id}, link=link
        )
    ).json()
    helpers.ok(shop.nova.propose(back))
    helpers.ok(shop.atlas.accept(back))
    helpers.ok(shop.nova.commit(back))
    shop.finish()
    for early in (False, True):
        with pytest.raises(ProblemError):
            _erase(shop, back, early=early)
    _erase(shop, deal, early=True)
    _erase(shop, back)


def test_running_deals_and_full_escrows_cannot_be_erased(
    world: World, atlas: Trader, nova: Trader
) -> None:
    offer = atlas.order(nova)
    helpers.ok(atlas.propose(offer))
    with pytest.raises(ProblemError, match="has ended"):
        erasure.erase(world.exchange, TransactionId(offer["id"]), early=True)

    terms = {
        "task": "x",
        "credits": "10",
        "deadline": "2027-02-01T00:00:00.000000Z",
    }
    schema = {each["name"]: each["terms"] for each in atlas.get("/templates")}[
        "paid-work"
    ]
    terms = {
        name: value
        for name, value in terms.items()
        if name in schema["properties"]
    }
    work = helpers.ok(
        atlas.draft("paid-work", terms, others={"seller": nova.id})
    ).json()
    helpers.ok(atlas.propose(work))
    helpers.ok(nova.accept(work))
    helpers.ok(atlas.commit(work))
    with pytest.raises(ProblemError, match="escrow"):
        erasure.erase(world.exchange, TransactionId(work["id"]), early=True)
    for owner in (atlas.owner, nova.owner):
        with pytest.raises(ProblemError, match="escrow"):
            erasure.erase_owner(world.exchange, owner.id)


def test_nobody_can_check_a_guess_about_an_erased_deal(shop: Shop) -> None:
    deal = _done(shop)

    def bodies(connection: Connection) -> list[Any]:
        query = select(tables.requests.c.body).where(
            tables.requests.c.result == deal["id"]
        )
        return list(connection.execute(query).scalars())

    database = shop.world.exchange.database
    assert None not in database.run(bodies)
    _erase(shop, deal, early=True)
    assert database.run(bodies) == [None]


def test_discarded_drafts_are_deleted(shop: Shop) -> None:
    atlas, exchange = shop.atlas, shop.world.exchange
    draft, kept = atlas.order(shop.nova), _done(shop)
    helpers.ok(atlas.send("POST", f"/transactions/{draft['id']}/discard"))
    erasure.erase_due(exchange)
    assert atlas.state(draft) == "cancelled"
    shop.world.clock.advance(timedelta(days=8))
    erasure.erase_due(exchange)
    assert (
        helpers.problem(atlas.send("GET", f"/transactions/{draft['id']}"))
        == "not-found"
    )
    assert atlas.state(kept) == "committed"
    assert draft["id"] not in _everything(shop.world)


class _Address(Terms):
    street: Annotated[str, PERSONAL]


class _Delivery(Terms):
    item: str
    to: _Address | None


def test_marked_fields_are_found_anywhere() -> None:
    assert template.has_personal_data(_Delivery)
    assert not template.has_personal_data(SmallRefund().terms)


def test_personal_data_goes_by_itself(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    ordinary = _done(shop)
    monkeypatch.setattr("barter.core.template.has_personal_data", bool)
    committed = _done(shop)
    cancelled = shop.world.accepted(shop.atlas, shop.nova)
    helpers.ok(shop.atlas.withdraw(cancelled))

    exchange, clock = shop.world.exchange, shop.world.clock
    assert erasure.erase_due(exchange) == 0
    clock.advance(MONTH)
    assert erasure.erase_due(exchange) == 1  # 30 days after it was cancelled.
    assert (
        helpers.problem(
            shop.atlas.send("GET", f"/transactions/{cancelled['id']}")
        )
        == "erased"
    )
    clock.advance(MONTH)
    assert erasure.erase_due(exchange) == 1  # 30 days after its last refund.
    assert (
        helpers.problem(
            shop.atlas.send("GET", f"/transactions/{committed['id']}")
        )
        == "erased"
    )
    assert shop.atlas.state(ordinary) == "committed"


def test_what_someone_still_needs_is_looked_at_every_day(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("barter.core.template.has_personal_data", bool)
    cancelled = shop.world.accepted(shop.atlas, shop.nova)
    helpers.ok(shop.atlas.withdraw(cancelled))
    exchange, clock = shop.world.exchange, shop.world.clock

    def needed(*_: object) -> None:
        raise ProblemError(409, "still-needed", "Something is in its escrow.")

    clock.advance(MONTH)
    with monkeypatch.context() as patch:
        patch.setattr(erasure, "_needed_until", needed)
        assert erasure.erase_due(exchange) == 0
    clock.advance(timedelta(days=1))
    assert erasure.erase_due(exchange) == 1


def test_an_owner_is_forgotten(shop: Shop) -> None:
    deal = _done(shop)
    exchange, owner = shop.world.exchange, shop.nova.owner
    offer = shop.world.accepted(shop.atlas, shop.nova)
    with pytest.raises(ProblemError, match="open deals"):
        erasure.erase_owner(exchange, owner.id)
    helpers.ok(shop.atlas.withdraw(offer))
    # Anyone could make these, so they prevent nothing.
    helpers.ok(shop.atlas.propose(shop.atlas.order(shop.nova)))
    erasure.erase_owner(exchange, owner.id)

    left = _everything(shop.world)
    assert "nova" not in left
    assert helpers.problem(shop.nova.send("GET", "/me")) == "not-registered"
    assert shop.atlas.state(deal) == "committed"
    with pytest.raises(ProblemError, match="operator"):
        erasure.erase_owner(exchange, exchange.operator)


def test_what_an_erased_deal_cost_is_forgotten_when_no_limit_needs_it(
    shop: Shop,
) -> None:
    exchange = shop.world.exchange
    deal, kept = shop.commit("3"), shop.commit("1")
    shop.finish()
    erasure.erase(exchange, TransactionId(deal["id"]), early=True)

    def known() -> set[str]:
        query = select(tables.commitments.c.transaction).distinct()
        return set(
            exchange.database.run(lambda c: c.execute(query).scalars().all())
        )

    erasure.erase_due(exchange)
    assert known() == {
        deal["id"],
        kept["id"],
    }  # It still counts towards this month's limit.
    shop.world.clock.advance(timedelta(days=32))
    erasure.erase_due(exchange)
    assert known() == {kept["id"]}
