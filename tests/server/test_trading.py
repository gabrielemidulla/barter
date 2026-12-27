"""Agents trade over HTTP."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from tests.server import helpers
from tests.server.helpers import ORDER, Trader, World
from transactor.protocol import receipts
from transactor.protocol.api import ReceiptInfo
from transactor.protocol.canonical import Salt
from transactor.protocol.envelope import Suggestion
from transactor.protocol.receipts import Outcome
from transactor.protocol.statements import StatementKind
from transactor.server.operations import agreements
from transactor.server.storage import deals, log, tables


def test_an_order_is_agreed_and_waits_for_the_worker(
    world: World, atlas: Trader, nova: Trader
) -> None:
    deal = atlas.order(nova)
    assert deal["state"] == "draft"
    assert atlas.balance("budget-eur") == ("5000", "0")
    assert helpers.ok(atlas.propose(deal)).json()["state"] == "proposed"
    assert helpers.ok(nova.accept(deal)).json()["state"] == "accepted"
    assert helpers.ok(atlas.commit(deal)).json()["state"] == "committing"

    assert atlas.balance("budget-eur") == ("5000", "1350")
    assert nova.balance("sensor") == ("100", "50")
    waiting = world.exchange.database.run(
        lambda connection: (
            connection.execute(select(tables.jobs.c.transaction))
            .scalars()
            .all()
        )
    )
    assert waiting == [deal["id"]]


def test_both_sides_get_the_same_receipt(atlas: Trader, nova: Trader) -> None:
    deal = _paid_work(atlas, nova)
    assert helpers.ok(atlas.commit(deal)).json()["state"] == "committed"
    path = f"/transactions/{deal['id']}/receipt"
    mine = ReceiptInfo.model_validate_json(atlas.send("GET", path).content)
    assert mine == ReceiptInfo.model_validate_json(
        nova.send("GET", path).content
    )
    receipt = receipts.verify(mine.token, mine.key, mine.content)
    assert receipt.outcome is Outcome.COMMITTED
    assert [s.agent for s in receipt.signatures] == [
        atlas.id,
        nova.id,
        atlas.id,
    ]


def test_escrow_is_released_by_a_linked_deal(
    atlas: Trader, nova: Trader
) -> None:
    deal = _paid_work(atlas, nova)
    helpers.ok(atlas.commit(deal))
    assert atlas.balance("credits") == ("400", "0")
    unlock = helpers.ok(
        atlas.draft(
            "unlock-work",
            {"credits": "100", "to": "seller"},
            link={"kind": "follows", "transaction": deal["id"]},
        )
    ).json()
    helpers.ok(atlas.propose(unlock))
    assert helpers.ok(atlas.commit(unlock)).json()["state"] == "committed"
    assert nova.balance("credits") == ("100", "0")


def test_a_new_agent_finishes_what_a_lost_one_began(
    world: World, atlas: Trader, nova: Trader
) -> None:
    deal = _paid_work(atlas, nova)
    helpers.ok(atlas.commit(deal))
    helpers.ok(atlas.owner.revoke(atlas, "key"))
    link = {"kind": "follows", "transaction": deal["id"]}
    terms = {"credits": "100", "to": "seller"}
    stranger = world.buyer("eve")
    assert (
        helpers.problem(stranger.draft("unlock-work", terms, link=link))
        == "invalid"
    )
    heir = world.trader("heir", owner=atlas.owner)
    unlock = helpers.ok(heir.draft("unlock-work", terms, link=link)).json()
    helpers.ok(heir.propose(unlock))
    assert helpers.ok(heir.commit(unlock)).json()["state"] == "committed"
    assert nova.balance("credits") == ("100", "0")


def test_a_deal_shows_its_parties_what_is_left_in_escrow(world: World) -> None:
    atlas, nova, stranger = (
        world.buyer(),
        world.seller(),
        world.seller("mallory"),
    )
    deal = _paid_work(atlas, nova)
    path = f"/transactions/{deal['id']}"
    assert atlas.get(path)["in_escrow"] == []
    helpers.ok(atlas.commit(deal))
    unlock = helpers.ok(
        atlas.draft(
            "unlock-work",
            {"credits": "60", "to": "seller"},
            link={"kind": "follows", "transaction": deal["id"]},
        )
    ).json()
    helpers.ok(atlas.propose(unlock))
    helpers.ok(atlas.commit(unlock))
    for party in (atlas, nova):
        [left] = party.get(path)["in_escrow"]
        assert (left["asset"], left["quantity"]) == (
            "credits@prn_operator",
            "40",
        )
    assert helpers.problem(stranger.send("GET", path)) == "not-found"


@pytest.mark.parametrize(
    "written",
    [
        "2026-12-31T10:00:00Z",
        "2026-12-31T11:00+01:00",
        "2026-12-31T10:00:00.000000Z",
    ],
)
def test_a_time_can_be_written_in_any_usual_way(
    atlas: Trader, nova: Trader, written: str
) -> None:
    terms = {"credits": "1", "deadline": written}
    deal = helpers.ok(
        atlas.draft("paid-work", terms, others={"seller": nova.id})
    ).json()
    assert deal["content"]["terms"]["deadline"] == "2026-12-31T10:00:00.000000Z"


@pytest.mark.parametrize(
    "written", ["2026-12-31T10:00:00", "2026-12-31", "tomorrow", 1798711200]
)
def test_an_unclear_time_is_refused(
    atlas: Trader, nova: Trader, written: str | int
) -> None:
    terms = {"credits": "1", "deadline": written}
    assert (
        helpers.problem(
            atlas.draft("paid-work", terms, others={"seller": nova.id})
        )
        == "invalid"
    )


def test_a_rejection_can_suggest_terms_and_a_revised_offer_replaces_the_old_one(
    atlas: Trader, nova: Trader
) -> None:
    first = atlas.order(nova, unit_price={"amount": "25", "currency": "EUR"})
    helpers.ok(atlas.propose(first))
    suggestion = Suggestion(terms=ORDER, salt=Salt("7b" * 32))
    helpers.ok(nova.sign(first, StatementKind.REJECT, suggestion))
    seen = atlas.get(f"/transactions/{first['id']}")
    assert (seen["state"], seen["reason"]) == ("cancelled", "rejected")
    assert seen["suggestion"]["terms"] == ORDER

    second = atlas.order(
        nova, link={"kind": "replaces", "transaction": first["id"]}
    )
    helpers.ok(atlas.propose(second))
    third = atlas.order(
        nova,
        quantity="40",
        link={"kind": "replaces", "transaction": second["id"]},
    )
    helpers.ok(atlas.propose(third))
    assert nova.state(second) == "cancelled"
    assert nova.state(third) == "proposed"


def test_a_changed_suggestion_is_refused(atlas: Trader, nova: Trader) -> None:
    deal = atlas.order(nova)
    helpers.ok(atlas.propose(deal))
    signed = Suggestion(terms=ORDER, salt=Salt("7b" * 32))
    body = nova.statement(deal, StatementKind.REJECT, signed)
    body["suggestion"]["terms"] = ORDER | {"quantity": "1"}
    assert (
        helpers.problem(
            nova.post(f"/transactions/{deal['id']}/statements", body)
        )
        == "wrong-signature"
    )
    assert nova.state(deal) == "proposed"


def test_a_person_approves_a_large_deal(world: World, nova: Trader) -> None:
    limit = {
        "asset": "EUR",
        "per_deal": "1500",
        "per_period": "3000",
        "approval_above": "1000",
    }
    atlas = world.buyer(limits=[limit])
    deal = atlas.order(nova)
    first = atlas.propose(deal)
    assert first.status_code == 202
    assert first.json()["state"] == "draft"
    assert atlas.owner.waiting() == [deal["id"]]
    assert helpers.problem(nova.owner.approve(atlas, deal)) == "not-found"
    assert (
        helpers.problem(atlas.owner.approve(atlas, deal | {"id": "txn_other"}))
        == "not-found"
    )

    helpers.ok(atlas.owner.approve(atlas, deal))
    assert atlas.owner.waiting() == []
    again = atlas.propose(deal)
    assert (again.status_code, again.json()["state"]) == (200, "proposed")
    assert again.json()["signatures"][0]["approved_by_principal"] is True


def test_repeating_a_request_changes_nothing(
    world: World, atlas: Trader, nova: Trader
) -> None:
    others = {"seller": nova.id}
    first = helpers.ok(
        atlas.draft("purchase-order", ORDER, request="r1", others=others)
    ).json()
    assert (
        helpers.ok(
            atlas.draft("purchase-order", ORDER, request="r1", others=others)
        ).json()
        == first
    )
    other = atlas.draft(
        "purchase-order", ORDER | {"quantity": "1"}, request="r1", others=others
    )
    assert helpers.problem(other) == "request-id-reused"
    assert (
        helpers.ok(
            nova.draft("listing", {"item": "sensor"}, request="r1")
        ).json()["id"]
        != first["id"]
    )

    path, body = (
        f"/transactions/{first['id']}/statements",
        atlas.statement(first, StatementKind.PROPOSE),
    )
    helpers.ok(atlas.post(path, body))
    entries = world.exchange.database.run(log.verify).position
    assert helpers.ok(atlas.post(path, body)).json()["state"] == "proposed"
    helpers.ok(nova.accept(first))
    assert helpers.ok(atlas.post(path, body)).json()["state"] == "accepted"
    assert world.exchange.database.run(log.verify).position == entries + 1


def test_strangers_cannot_tell_that_a_deal_exists(
    world: World, atlas: Trader, nova: Trader
) -> None:
    eve = world.trader("eve")
    deal = atlas.order(nova)
    missing = {"id": "txn_missing", "envelope": deal["envelope"]}
    for reader in (nova, eve):
        # The seller does not hear about a draft either.
        assert (
            helpers.problem(reader.send("GET", f"/transactions/{deal['id']}"))
            == "not-found"
        )
        assert reader.get("/transactions")["items"] == []
        assert reader.accept(deal).json() == reader.accept(missing).json()
    helpers.ok(atlas.propose(deal))
    assert nova.state(deal) == "proposed"
    assert [item["id"] for item in nova.get("/transactions")["items"]] == [
        deal["id"]
    ]
    assert eve.accept(deal).json() == eve.accept(missing).json()
    assert (
        helpers.problem(eve.send("GET", f"/transactions/{deal['id']}/receipt"))
        == "not-found"
    )
    link = {"kind": "follows", "transaction": deal["id"]}
    lost = link | {"transaction": "txn_missing"}
    others = {"seller": nova.id}
    answers = [
        eve.draft("purchase-order", ORDER, others=others, link=item).json()
        for item in (link, lost)
    ]
    assert answers[0] == answers[1]


def test_a_discarded_draft_stays_private(
    world: World, atlas: Trader, nova: Trader
) -> None:
    deal = atlas.order(nova)
    entries = world.exchange.database.run(log.verify).position
    path = f"/transactions/{deal['id']}/discard"
    assert helpers.problem(nova.post(path, {})) == "not-found"
    assert helpers.ok(atlas.post(path, {})).json()["state"] == "cancelled"
    assert helpers.ok(atlas.post(path, {})).json()["state"] == "cancelled"
    assert (
        helpers.problem(nova.send("GET", f"/transactions/{deal['id']}"))
        == "not-found"
    )
    assert helpers.problem(atlas.propose(deal)) == "wrong-state"
    assert (
        helpers.problem(
            atlas.send("GET", f"/transactions/{deal['id']}/receipt")
        )
        == "not-found"
    )
    assert world.exchange.database.run(log.verify).position == entries


def test_a_public_listing_is_open_to_everyone_until_it_closes(
    atlas: Trader, nova: Trader
) -> None:
    listing = helpers.ok(nova.draft("listing", {"item": "sensor"})).json()
    helpers.ok(nova.propose(listing))
    assert atlas.get("/transactions?scope=public")["items"] == []
    helpers.ok(nova.commit(listing))
    [seen] = atlas.get("/transactions?scope=public")["items"]
    assert seen["id"] == listing["id"]
    order = atlas.order(
        nova, link={"kind": "follows", "transaction": listing["id"]}
    )
    helpers.ok(atlas.propose(order))

    link = {"kind": "reverses", "transaction": listing["id"]}
    close = helpers.ok(
        nova.draft("close-listing", {"item": "sensor"}, link=link)
    ).json()
    helpers.ok(nova.propose(close))
    helpers.ok(nova.commit(close))
    assert atlas.get("/transactions?scope=public")["items"] == []
    assert (
        helpers.problem(atlas.send("GET", f"/transactions/{listing['id']}"))
        == "not-found"
    )
    assert nova.state(listing) == "committed"
    assert (
        helpers.problem(nova.accept(order)) == "linked-deal-does-not-allow-it"
    )


def test_deadlines_follow_the_exchange_clock(
    world: World, atlas: Trader, nova: Trader
) -> None:
    signed, unsigned, late = (
        atlas.order(nova),
        atlas.order(nova),
        atlas.order(nova, quantity="1"),
    )
    helpers.ok(atlas.propose(signed))
    helpers.ok(atlas.propose(late))
    world.clock.advance(timedelta(hours=24))
    for _ in range(2):
        assert helpers.ok(nova.accept(late)).json()["reason"] == "expired"
    assert agreements.expire_due(world.exchange) == 2
    assert agreements.expire_due(world.exchange) == 0
    assert (atlas.state(signed), atlas.state(unsigned)) == (
        "cancelled",
        "cancelled",
    )
    assert nova.get(f"/transactions/{signed['id']}/receipt")["token"]


def test_a_mandate_limit_counts_every_open_deal(
    world: World, atlas: Trader
) -> None:
    nova = world.seller(sensors="1000")
    first, second, third = (atlas.order(nova) for _ in range(3))
    helpers.ok(atlas.propose(first))
    helpers.ok(atlas.propose(second))
    assert helpers.problem(atlas.propose(third)) == "mandate-does-not-allow-it"
    helpers.ok(atlas.withdraw(first))
    helpers.ok(atlas.propose(third))


def test_a_commit_that_no_longer_fits_is_cancelled(
    world: World, atlas: Trader, nova: Trader
) -> None:
    first, second = (world.accepted(atlas, nova) for _ in range(2))
    helpers.ok(atlas.commit(first))
    helpers.ok(nova.owner.issue("sensor", "49", change="remove"))
    assert (
        helpers.problem(nova.owner.issue("sensor", "2", change="remove"))
        == "not-enough-units"
    )
    done = helpers.ok(atlas.commit(second)).json()
    assert (done["state"], done["reason"]) == ("cancelled", "condition-not-met")
    assert atlas.balance("budget-eur") == ("5000", "1350")


@pytest.mark.parametrize(
    ("changes", "says"),
    [
        ({"quantity": 50}, "quantity"),
        ({"quantity": "50.0"}, "quantity"),
        ({"quantity": 1.5}, "floating-point"),
        ({"surprise": "1"}, "surprise"),
        ({"quantity": "9" * 30}, "too long"),
    ],
)
def test_bad_terms_are_explained(
    atlas: Trader, nova: Trader, changes: dict[str, object], says: str
) -> None:
    answer = atlas.draft(
        "purchase-order", ORDER | changes, others={"seller": nova.id}
    )
    assert helpers.problem(answer) == "invalid"
    assert says in answer.json()["title"]


def test_the_parties_must_fit_the_template(atlas: Trader, nova: Trader) -> None:
    for others in (
        {},
        {"buyer": nova.id},
        {"seller": atlas.id},
        {"seller": "agt_nobody"},
    ):
        assert (
            helpers.problem(atlas.draft("purchase-order", ORDER, others=others))
            == "invalid"
        )
    assert helpers.problem(atlas.draft("no-such-thing", ORDER)) == "invalid"


def test_lists_can_be_filtered_and_read_in_parts(
    atlas: Trader, nova: Trader
) -> None:
    made = [atlas.order(nova)["id"] for _ in range(5)]
    seen: list[str] = []
    after: int | None = 0
    while after is not None:
        page = atlas.get(f"/transactions?limit=2&after={after}")
        seen += [item["id"] for item in page["items"]]
        after = page["next"]
    assert seen == made
    assert (
        atlas.get("/transactions?state=accepted&state=proposed")["items"] == []
    )


def test_every_state_survives_saving(
    world: World, atlas: Trader, nova: Trader
) -> None:
    deal = atlas.order(nova)
    database = world.exchange.database
    steps = (atlas.propose, nova.accept, atlas.commit)
    before = database.run(lambda connection: deals.load(connection, deal["id"]))
    assert before is not None
    for step in steps:
        helpers.ok(step(deal))
        after = database.run(
            lambda connection: deals.load(connection, deal["id"])
        )
        assert after is not None
        assert after.deal == before.deal
        assert type(after) is not type(before)
        before = after


def test_dead_deals_do_not_hide_what_needs_approval(
    world: World, nova: Trader
) -> None:
    limit = {
        "asset": "EUR",
        "per_deal": "1500",
        "per_period": "3000",
        "approval_above": "10",
    }
    atlas = world.buyer(limits=[limit])
    for _ in range(101):
        dead = atlas.order(nova, quantity="1")
        assert atlas.propose(dead).status_code == 202
        helpers.ok(atlas.post(f"/transactions/{dead['id']}/discard", {}))
    alive = atlas.order(nova)
    assert atlas.propose(alive).status_code == 202
    assert atlas.owner.waiting() == [alive["id"]]

    atlas.owner.give_mandate(atlas)
    signed = atlas.propose(alive)
    assert (signed.status_code, signed.json()["waiting_for_approval"]) == (
        200,
        False,
    )
    assert atlas.owner.waiting() == []


def test_a_refund_only_fits_its_own_kind_of_deal(
    atlas: Trader, nova: Trader
) -> None:
    deal = _paid_work(atlas, nova)
    helpers.ok(atlas.commit(deal))
    terms = {
        "item": "sensor",
        "quantity": "1",
        "money": {"amount": "1", "currency": "EUR"},
    }
    link = {"kind": "reverses", "transaction": deal["id"]}
    others = {"buyer": atlas.id}
    assert (
        helpers.problem(nova.draft("refund", terms, others=others, link=link))
        == "invalid"
    )


def test_the_reason_does_not_show_whose_side_fell_short(
    world: World, nova: Trader
) -> None:
    atlas = world.buyer(budget="10")
    deal = world.accepted(atlas, nova)
    assert (
        helpers.ok(atlas.commit(deal)).json()["reason"] == "condition-not-met"
    )


def _paid_work(buyer: Trader, seller: Trader) -> dict[str, object]:
    terms = {"credits": "100", "deadline": "2027-01-10T00:00:00.000000Z"}
    deal = helpers.ok(
        buyer.draft("paid-work", terms, others={"seller": seller.id})
    ).json()
    helpers.ok(buyer.propose(deal))
    helpers.ok(seller.accept(deal))
    return deal
