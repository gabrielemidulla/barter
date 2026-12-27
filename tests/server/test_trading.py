"""Agents trade over HTTP."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from tests.server.kit import ORDER, Trader, World, ok, problem
from transactor.protocol.api import ReceiptInfo
from transactor.protocol.canonical import Salt
from transactor.protocol.envelope import Suggestion
from transactor.protocol.receipts import Outcome, verify
from transactor.protocol.statements import Action
from transactor.server.operations import agreements
from transactor.server.storage import deals, log
from transactor.server.storage.tables import jobs


def test_an_order_is_agreed_and_waits_for_the_worker(
    world: World, atlas: Trader, nova: Trader
) -> None:
    deal = atlas.order(nova)
    assert deal["state"] == "draft"
    assert atlas.balance("budget-eur") == ("5000", "0")
    assert ok(atlas.propose(deal)).json()["state"] == "proposed"
    assert ok(nova.accept(deal)).json()["state"] == "accepted"
    assert ok(atlas.commit(deal)).json()["state"] == "committing"

    assert atlas.balance("budget-eur") == ("5000", "1350")
    assert nova.balance("sensor") == ("100", "50")
    waiting = world.exchange.database.run(
        lambda connection: connection.execute(select(jobs.c.transaction)).scalars().all()
    )
    assert waiting == [deal["id"]]


def test_both_sides_get_the_same_receipt(atlas: Trader, nova: Trader) -> None:
    deal = _paid_work(atlas, nova)
    assert ok(atlas.commit(deal)).json()["state"] == "committed"
    path = f"/transactions/{deal['id']}/receipt"
    mine = ReceiptInfo.model_validate_json(atlas.send("GET", path).content)
    assert mine == ReceiptInfo.model_validate_json(nova.send("GET", path).content)
    receipt = verify(mine.token, mine.key, mine.content)
    assert receipt.outcome is Outcome.COMMITTED
    assert [s.agent for s in receipt.signatures] == [atlas.id, nova.id, atlas.id]


def test_escrow_is_released_by_a_linked_deal(atlas: Trader, nova: Trader) -> None:
    deal = _paid_work(atlas, nova)
    ok(atlas.commit(deal))
    assert atlas.balance("credits") == ("400", "0")
    unlock = ok(
        atlas.draft(
            "unlock-work",
            {"credits": "100", "to": "seller"},
            link={"kind": "follows", "transaction": deal["id"]},
        )
    ).json()
    ok(atlas.propose(unlock))
    assert ok(atlas.commit(unlock)).json()["state"] == "committed"
    assert nova.balance("credits") == ("100", "0")


def test_a_new_agent_finishes_what_a_lost_one_began(
    world: World, atlas: Trader, nova: Trader
) -> None:
    deal = _paid_work(atlas, nova)
    ok(atlas.commit(deal))
    ok(atlas.owner.revoke(atlas, "key"))
    link = {"kind": "follows", "transaction": deal["id"]}
    terms = {"credits": "100", "to": "seller"}
    stranger = world.buyer("eve")
    assert problem(stranger.draft("unlock-work", terms, link=link)) == "invalid"
    heir = world.trader("heir", owner=atlas.owner)
    unlock = ok(heir.draft("unlock-work", terms, link=link)).json()
    ok(heir.propose(unlock))
    assert ok(heir.commit(unlock)).json()["state"] == "committed"
    assert nova.balance("credits") == ("100", "0")


def test_a_deal_shows_its_parties_what_is_left_in_escrow(world: World) -> None:
    atlas, nova, stranger = world.buyer(), world.seller(), world.seller("mallory")
    deal = _paid_work(atlas, nova)
    path = f"/transactions/{deal['id']}"
    assert atlas.get(path)["in_escrow"] == []
    ok(atlas.commit(deal))
    unlock = ok(
        atlas.draft(
            "unlock-work",
            {"credits": "60", "to": "seller"},
            link={"kind": "follows", "transaction": deal["id"]},
        )
    ).json()
    ok(atlas.propose(unlock))
    ok(atlas.commit(unlock))
    for party in (atlas, nova):
        [left] = party.get(path)["in_escrow"]
        assert (left["asset"], left["quantity"]) == ("credits", "40")
    assert problem(stranger.send("GET", path)) == "not-found"


@pytest.mark.parametrize(
    "written", ["2026-12-31T10:00:00Z", "2026-12-31T11:00+01:00", "2026-12-31T10:00:00.000000Z"]
)
def test_a_time_can_be_written_in_any_usual_way(atlas: Trader, nova: Trader, written: str) -> None:
    terms = {"credits": "1", "deadline": written}
    deal = ok(atlas.draft("paid-work", terms, others={"seller": nova.id})).json()
    assert deal["content"]["terms"]["deadline"] == "2026-12-31T10:00:00.000000Z"


@pytest.mark.parametrize("written", ["2026-12-31T10:00:00", "2026-12-31", "tomorrow", 1798711200])
def test_an_unclear_time_is_refused(atlas: Trader, nova: Trader, written: str | int) -> None:
    terms = {"credits": "1", "deadline": written}
    assert problem(atlas.draft("paid-work", terms, others={"seller": nova.id})) == "invalid"


def test_a_rejection_can_suggest_terms_and_a_revised_offer_replaces_the_old_one(
    atlas: Trader, nova: Trader
) -> None:
    first = atlas.order(nova, unit_price={"amount": "25", "currency": "EUR"})
    ok(atlas.propose(first))
    suggestion = Suggestion(terms=ORDER, salt=Salt("7b" * 32))
    ok(nova.sign(first, Action.REJECT, suggestion))
    seen = atlas.get(f"/transactions/{first['id']}")
    assert (seen["state"], seen["reason"]) == ("cancelled", "rejected")
    assert seen["suggestion"]["terms"] == ORDER

    second = atlas.order(nova, link={"kind": "replaces", "transaction": first["id"]})
    ok(atlas.propose(second))
    third = atlas.order(nova, quantity="40", link={"kind": "replaces", "transaction": second["id"]})
    ok(atlas.propose(third))
    assert nova.state(second) == "cancelled"
    assert nova.state(third) == "proposed"


def test_a_changed_suggestion_is_refused(atlas: Trader, nova: Trader) -> None:
    deal = atlas.order(nova)
    ok(atlas.propose(deal))
    signed = Suggestion(terms=ORDER, salt=Salt("7b" * 32))
    body = nova.statement(deal, Action.REJECT, signed)
    body["suggestion"]["terms"] = ORDER | {"quantity": "1"}
    assert problem(nova.post(f"/transactions/{deal['id']}/statements", body)) == "wrong-signature"
    assert nova.state(deal) == "proposed"


def test_a_person_approves_a_large_deal(world: World, nova: Trader) -> None:
    limit = {"currency": "EUR", "per_deal": "1500", "per_period": "3000", "approval_above": "1000"}
    atlas = world.buyer(limits=[limit])
    deal = atlas.order(nova)
    first = atlas.propose(deal)
    assert first.status_code == 202
    assert first.json()["state"] == "draft"
    assert atlas.owner.waiting() == [deal["id"]]
    assert problem(nova.owner.approve(atlas, deal)) == "not-found"
    assert problem(atlas.owner.approve(atlas, deal | {"id": "txn_other"})) == "not-found"

    ok(atlas.owner.approve(atlas, deal))
    assert atlas.owner.waiting() == []
    again = atlas.propose(deal)
    assert (again.status_code, again.json()["state"]) == (200, "proposed")
    assert again.json()["signatures"][0]["approved_by_principal"] is True


def test_repeating_a_request_changes_nothing(world: World, atlas: Trader, nova: Trader) -> None:
    others = {"seller": nova.id}
    first = ok(atlas.draft("purchase-order", ORDER, request="r1", others=others)).json()
    assert ok(atlas.draft("purchase-order", ORDER, request="r1", others=others)).json() == first
    other = atlas.draft("purchase-order", ORDER | {"quantity": "1"}, request="r1", others=others)
    assert problem(other) == "request-id-reused"
    assert ok(nova.draft("listing", {"item": "sensor"}, request="r1")).json()["id"] != first["id"]

    path, body = f"/transactions/{first['id']}/statements", atlas.statement(first, Action.PROPOSE)
    ok(atlas.post(path, body))
    entries = world.exchange.database.run(log.verify).position
    assert ok(atlas.post(path, body)).json()["state"] == "proposed"
    ok(nova.accept(first))
    assert ok(atlas.post(path, body)).json()["state"] == "accepted"
    assert world.exchange.database.run(log.verify).position == entries + 1


def test_strangers_cannot_tell_that_a_deal_exists(
    world: World, atlas: Trader, nova: Trader
) -> None:
    eve = world.trader("eve")
    deal = atlas.order(nova)
    missing = {"id": "txn_missing", "envelope": deal["envelope"]}
    for reader in (nova, eve):
        # The seller does not hear about a draft either.
        assert problem(reader.send("GET", f"/transactions/{deal['id']}")) == "not-found"
        assert reader.get("/transactions")["items"] == []
        assert reader.accept(deal).json() == reader.accept(missing).json()
    ok(atlas.propose(deal))
    assert nova.state(deal) == "proposed"
    assert [item["id"] for item in nova.get("/transactions")["items"]] == [deal["id"]]
    assert eve.accept(deal).json() == eve.accept(missing).json()
    assert problem(eve.send("GET", f"/transactions/{deal['id']}/receipt")) == "not-found"
    link = {"kind": "follows", "transaction": deal["id"]}
    lost = link | {"transaction": "txn_missing"}
    others = {"seller": nova.id}
    answers = [
        eve.draft("purchase-order", ORDER, others=others, link=item).json() for item in (link, lost)
    ]
    assert answers[0] == answers[1]


def test_a_discarded_draft_stays_private(world: World, atlas: Trader, nova: Trader) -> None:
    deal = atlas.order(nova)
    entries = world.exchange.database.run(log.verify).position
    path = f"/transactions/{deal['id']}/discard"
    assert problem(nova.post(path, {})) == "not-found"
    assert ok(atlas.post(path, {})).json()["state"] == "cancelled"
    assert ok(atlas.post(path, {})).json()["state"] == "cancelled"
    assert problem(nova.send("GET", f"/transactions/{deal['id']}")) == "not-found"
    assert problem(atlas.propose(deal)) == "wrong-state"
    assert problem(atlas.send("GET", f"/transactions/{deal['id']}/receipt")) == "not-found"
    assert world.exchange.database.run(log.verify).position == entries


def test_a_public_listing_is_open_to_everyone_until_it_closes(atlas: Trader, nova: Trader) -> None:
    listing = ok(nova.draft("listing", {"item": "sensor"})).json()
    ok(nova.propose(listing))
    assert atlas.get("/transactions?scope=public")["items"] == []
    ok(nova.commit(listing))
    [seen] = atlas.get("/transactions?scope=public")["items"]
    assert seen["id"] == listing["id"]
    order = atlas.order(nova, link={"kind": "follows", "transaction": listing["id"]})
    ok(atlas.propose(order))

    link = {"kind": "reverses", "transaction": listing["id"]}
    close = ok(nova.draft("close-listing", {"item": "sensor"}, link=link)).json()
    ok(nova.propose(close))
    ok(nova.commit(close))
    assert atlas.get("/transactions?scope=public")["items"] == []
    assert problem(atlas.send("GET", f"/transactions/{listing['id']}")) == "not-found"
    assert nova.state(listing) == "committed"
    assert problem(nova.accept(order)) == "linked-deal-does-not-allow-it"


def test_deadlines_follow_the_exchange_clock(world: World, atlas: Trader, nova: Trader) -> None:
    signed, unsigned, late = atlas.order(nova), atlas.order(nova), atlas.order(nova, quantity="1")
    ok(atlas.propose(signed))
    ok(atlas.propose(late))
    world.clock.advance(timedelta(hours=24))
    for _ in range(2):
        assert ok(nova.accept(late)).json()["reason"] == "expired"
    assert agreements.expire_due(world.exchange) == 2
    assert agreements.expire_due(world.exchange) == 0
    assert (atlas.state(signed), atlas.state(unsigned)) == ("cancelled", "cancelled")
    assert nova.get(f"/transactions/{signed['id']}/receipt")["token"]


def test_a_mandate_limit_counts_every_open_deal(world: World, atlas: Trader) -> None:
    nova = world.seller(sensors="1000")
    first, second, third = (atlas.order(nova) for _ in range(3))
    ok(atlas.propose(first))
    ok(atlas.propose(second))
    assert problem(atlas.propose(third)) == "mandate-does-not-allow-it"
    ok(atlas.withdraw(first))
    ok(atlas.propose(third))


def test_a_commit_that_no_longer_fits_is_cancelled(
    world: World, atlas: Trader, nova: Trader
) -> None:
    first, second = (world.accepted(atlas, nova) for _ in range(2))
    ok(atlas.commit(first))
    ok(nova.owner.issue("sensor", "49", change="remove"))
    assert problem(nova.owner.issue("sensor", "2", change="remove")) == "not-enough-units"
    done = ok(atlas.commit(second)).json()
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
    answer = atlas.draft("purchase-order", ORDER | changes, others={"seller": nova.id})
    assert problem(answer) == "invalid"
    assert says in answer.json()["title"]


def test_the_parties_must_fit_the_template(atlas: Trader, nova: Trader) -> None:
    for others in ({}, {"buyer": nova.id}, {"seller": atlas.id}, {"seller": "agt_nobody"}):
        assert problem(atlas.draft("purchase-order", ORDER, others=others)) == "invalid"
    assert problem(atlas.draft("no-such-thing", ORDER)) == "invalid"


def test_lists_can_be_filtered_and_read_in_parts(atlas: Trader, nova: Trader) -> None:
    made = [atlas.order(nova)["id"] for _ in range(5)]
    seen: list[str] = []
    after: int | None = 0
    while after is not None:
        page = atlas.get(f"/transactions?limit=2&after={after}")
        seen += [item["id"] for item in page["items"]]
        after = page["next"]
    assert seen == made
    assert atlas.get("/transactions?state=accepted&state=proposed")["items"] == []


def test_every_state_survives_saving(world: World, atlas: Trader, nova: Trader) -> None:
    deal = atlas.order(nova)
    database = world.exchange.database
    steps = (atlas.propose, nova.accept, atlas.commit)
    before = database.run(lambda connection: deals.load(connection, deal["id"]))
    assert before is not None
    for step in steps:
        ok(step(deal))
        after = database.run(lambda connection: deals.load(connection, deal["id"]))
        assert after is not None
        assert after.deal == before.deal
        assert type(after) is not type(before)
        before = after


def test_dead_deals_do_not_hide_what_needs_approval(world: World, nova: Trader) -> None:
    limit = {"currency": "EUR", "per_deal": "1500", "per_period": "3000", "approval_above": "10"}
    atlas = world.buyer(limits=[limit])
    for _ in range(101):
        dead = atlas.order(nova, quantity="1")
        assert atlas.propose(dead).status_code == 202
        ok(atlas.post(f"/transactions/{dead['id']}/discard", {}))
    alive = atlas.order(nova)
    assert atlas.propose(alive).status_code == 202
    assert atlas.owner.waiting() == [alive["id"]]

    atlas.owner.give_mandate(atlas)
    signed = atlas.propose(alive)
    assert (signed.status_code, signed.json()["waiting_for_approval"]) == (200, False)
    assert atlas.owner.waiting() == []


def test_a_refund_only_fits_its_own_kind_of_deal(atlas: Trader, nova: Trader) -> None:
    deal = _paid_work(atlas, nova)
    ok(atlas.commit(deal))
    terms = {"item": "sensor", "quantity": "1", "money": {"amount": "1", "currency": "EUR"}}
    link = {"kind": "reverses", "transaction": deal["id"]}
    others = {"buyer": atlas.id}
    assert problem(nova.draft("refund", terms, others=others, link=link)) == "invalid"


def test_the_reason_does_not_show_whose_side_fell_short(world: World, nova: Trader) -> None:
    atlas = world.buyer(budget="10")
    deal = world.accepted(atlas, nova)
    assert ok(atlas.commit(deal)).json()["reason"] == "condition-not-met"


def _paid_work(buyer: Trader, seller: Trader) -> dict[str, object]:
    terms = {"credits": "100", "deadline": "2027-01-10T00:00:00.000000Z"}
    deal = ok(buyer.draft("paid-work", terms, others={"seller": seller.id})).json()
    ok(buyer.propose(deal))
    ok(seller.accept(deal))
    return deal
