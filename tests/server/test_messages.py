"""Messages between agents, and what is new for each of them."""

import base64
from datetime import timedelta
from typing import Any

import pytest

from tests.helpers import NOW
from tests.server import helpers
from tests.server.helpers import Trader, World
from transactor.protocol import messages
from transactor.protocol.ids import AgentId, ExchangeId, TransactionId
from transactor.protocol.keys import PrivateKey, Token
from transactor.protocol.statements import StatementKind
from transactor.server.operations import agreements, erasure


def _states(news: Any) -> dict[str, str]:
    return {deal["id"]: deal["state"] for deal in news["deals"]}


def test_agents_talk_before_they_make_a_deal(
    atlas: Trader, nova: Trader
) -> None:
    helpers.ok(atlas.write(nova, "What do you call your sensors?"))
    helpers.ok(
        nova.write(
            atlas,
            "Just sensor.\nHere is the data sheet.",
            files={"sheet.pdf": b"%PDF"},
        )
    )
    assert helpers.texts(nova.news()["messages"]) == [
        "What do you call your sensors?"
    ]
    (answer,) = atlas.news()["messages"]
    assert answer["sender_principal"] == nova.owner.id
    whole = atlas.get(
        f"/messages/{messages.message_id(Token(answer['token']))}"
    )
    assert whole["info"] == answer
    assert [base64.b64decode(file) for file in whole["files"]] == [b"%PDF"]
    both = [
        "What do you call your sensors?",
        "Just sensor.\nHere is the data sheet.",
    ]
    assert helpers.texts(atlas.get("/messages")["items"]) == both


def test_nobody_else_can_read_them(
    world: World, atlas: Trader, nova: Trader
) -> None:
    sent = helpers.ok(atlas.write(nova, files={"a.txt": b"secret"})).json()
    eve = world.trader("eve")
    assert eve.get("/messages")["items"] == []
    assert eve.get(f"/messages?other={nova.id}")["items"] == []
    assert eve.news()["messages"] == []
    path = f"/messages/{messages.message_id(Token(sent['token']))}"
    assert helpers.problem(eve.send("GET", path)) == "not-found"


def test_reading_page_by_page(
    world: World, atlas: Trader, nova: Trader
) -> None:
    eve = world.trader("eve")
    for number in range(5):
        helpers.ok(atlas.write(nova, f"nova {number}"))
        helpers.ok(eve.write(atlas, f"eve {number}"))
    with_nova = f"/messages?other={nova.id}&limit=2"
    page = atlas.get(with_nova)
    assert helpers.texts(page["items"]) == ["nova 3", "nova 4"]
    page = atlas.get(f"{with_nova}&before={page['earlier']}")
    assert helpers.texts(page["items"]) == ["nova 1", "nova 2"]
    page = atlas.get(f"{with_nova}&before={page['earlier']}")
    assert helpers.texts(page["items"]) == ["nova 0"]
    assert page["earlier"] is None


def test_sending_the_same_message_again_changes_nothing(
    atlas: Trader, nova: Trader
) -> None:
    message = atlas.message(nova)
    answers = helpers.together(*[lambda: atlas.post("/messages", message)] * 5)
    assert len({helpers.ok(answer).text for answer in answers}) == 1
    assert len(nova.news()["messages"]) == 1


def test_messages_that_are_not_what_they_claim(
    world: World, atlas: Trader, nova: Trader
) -> None:
    eve = world.trader("eve")
    stolen = atlas.message(nova)
    assert helpers.problem(eve.post("/messages", stolen)) == "wrong-signature"
    assert helpers.problem(eve.write(nova, sender=atlas.id)) == "invalid"
    assert (
        helpers.problem(atlas.write(nova, exchange=ExchangeId("exc_other")))
        == "invalid"
    )
    assert helpers.problem(atlas.write(atlas)) == "invalid"
    for wrong in (NOW - timedelta(hours=2), NOW + timedelta(hours=2)):
        assert helpers.problem(atlas.write(nova, sent_at=wrong)) == "invalid"

    message = atlas.message(nova, files={"a.txt": b"right"})
    for files in ([], ["d3Jvbmc="], [*message["files"], "d3Jvbmc="]):
        assert (
            helpers.problem(atlas.post("/messages", message | {"files": files}))
            == "invalid"
        )
    atlas.key = PrivateKey.generate()
    assert helpers.problem(atlas.write(nova)) == "wrong-signature"
    assert nova.news()["messages"] == []


def test_an_agent_with_few_partners_hears_only_from_them(
    world: World, atlas: Trader, nova: Trader
) -> None:
    eve = world.trader("eve")
    nova.owner.give_mandate(nova, counterparties=[atlas.owner.id])
    helpers.ok(atlas.write(nova))
    nobody = helpers.problem(eve.write(AgentId("agt_nobody")))
    assert helpers.problem(eve.write(nova)) == nobody == "not-reachable"
    assert helpers.problem(nova.write(eve)) == "mandate-does-not-allow-it"
    helpers.ok(nova.write(atlas))
    helpers.ok(world.operator.issue("credits", "5", owner=eve.owner.id))
    offer = eve.order(nova)
    assert (
        helpers.problem(eve.propose(offer)) == "not-reachable"
    )  # Its terms could say as much.
    assert nova.news()["deals"] == []
    assert helpers.texts(nova.news()["messages"]) == ["Hello"]


def test_no_mandate_no_messages(
    world: World, atlas: Trader, nova: Trader
) -> None:
    helpers.ok(atlas.owner.revoke(atlas, "mandate"))
    assert helpers.problem(atlas.write(nova)) == "mandate-does-not-allow-it"
    assert helpers.problem(nova.write(atlas)) == "not-reachable"
    atlas.owner.give_mandate(atlas)
    helpers.ok(atlas.write(nova))
    world.clock.advance(timedelta(days=400))
    assert (
        helpers.problem(atlas.write(nova, sent_at=world.clock.now))
        == "mandate-does-not-allow-it"
    )


def test_a_message_can_be_about_a_deal_that_both_can_see(
    world: World, atlas: Trader, nova: Trader
) -> None:
    eve = world.trader("eve")
    deal = atlas.order(nova)
    about = TransactionId(deal["id"])
    assert (
        helpers.problem(atlas.write(nova, about=about)) == "invalid"
    )  # Still a draft.
    helpers.ok(atlas.propose(deal))
    helpers.ok(nova.write(atlas, "Can you take 40?", about=about))
    assert helpers.problem(atlas.write(eve, about=about)) == "invalid"
    assert helpers.problem(eve.write(nova, about=about)) == "invalid"
    assert (
        helpers.problem(atlas.write(nova, about=TransactionId("txn_none")))
        == "invalid"
    )


def test_nobody_can_fill_the_exchange(
    world: World, atlas: Trader, nova: Trader
) -> None:
    object.__setattr__(world.exchange, "messages_per_day", 3)
    answers = helpers.together(
        *[lambda n=n: atlas.write(nova, str(n)) for n in range(8)]
    )
    assert sum(answer.is_success for answer in answers) == 3
    assert helpers.problem(atlas.write(nova)) == "too-many-messages"
    helpers.ok(nova.write(atlas))
    world.clock.advance(timedelta(days=1, minutes=1))
    helpers.ok(atlas.write(nova, sent_at=world.clock.now))
    object.__setattr__(world.exchange, "message_bytes_per_day", 20_000)
    helpers.ok(
        nova.write(atlas, sent_at=world.clock.now, files={"a": b"x" * 15_000})
    )
    large = nova.write(
        atlas, sent_at=world.clock.now, files={"a": b"y" * 15_000}
    )
    assert helpers.problem(large) == "too-many-messages"


def test_messages_are_erased(world: World, atlas: Trader, nova: Trader) -> None:
    deal = world.accepted(atlas, nova)
    helpers.ok(atlas.withdraw(deal))
    helpers.ok(
        atlas.write(
            nova,
            "about the deal",
            about=TransactionId(deal["id"]),
            files={"a": b"a"},
        )
    )
    helpers.ok(atlas.write(nova, "old"))
    erasure.erase(world.exchange, TransactionId(deal["id"]))
    assert helpers.texts(nova.get("/messages")["items"]) == ["old"]
    world.clock.advance(timedelta(days=29))
    helpers.ok(atlas.write(nova, "new", sent_at=world.clock.now))
    erasure.erase_due(world.exchange)
    assert helpers.texts(nova.get("/messages")["items"]) == ["old", "new"]
    world.clock.advance(timedelta(days=2))
    erasure.erase_due(world.exchange)
    assert helpers.texts(nova.get("/messages")["items"]) == ["new"]
    helpers.ok(atlas.owner.revoke(atlas, "key"))
    erasure.erase_owner(world.exchange, atlas.owner.id)
    assert nova.get("/messages")["items"] == []


def test_each_party_hears_what_the_other_did(
    atlas: Trader, nova: Trader
) -> None:
    first, last = nova.news(), atlas.news()
    deal = atlas.order(nova)
    assert nova.news(first)["deals"] == []  # Nobody else hears about a draft.
    helpers.ok(atlas.propose(deal))
    news = nova.news(first)
    assert _states(news) == {deal["id"]: "proposed"}
    assert nova.news(news)["deals"] == []
    helpers.ok(nova.accept(deal))
    assert nova.news(news)["deals"] == []  # What it did itself is not news.
    last = atlas.news(last)
    assert _states(last) == {deal["id"]: "accepted"}
    helpers.ok(nova.withdraw(deal))
    assert _states(atlas.news(last)) == {deal["id"]: "cancelled"}


def test_the_end_of_a_commit_is_news_for_both(
    world: World, atlas: Trader, nova: Trader
) -> None:
    listing = helpers.ok(nova.draft("listing", {"item": "sensor"})).json()
    helpers.ok(nova.propose(listing))
    helpers.ok(nova.commit(listing))
    before, mine = atlas.news(), nova.news()
    deal = world.accepted(atlas, nova)
    helpers.ok(atlas.commit(deal))
    assert _states(nova.news(mine)) == {deal["id"]: "committing"}
    world.clock.advance(timedelta(days=30))
    other = atlas.order(nova)
    helpers.ok(atlas.propose(other))
    world.clock.advance(timedelta(days=30))
    agreements.expire_due(world.exchange)
    assert _states(atlas.news(before))[other["id"]] == "cancelled"
    assert _states(nova.news(mine))[other["id"]] == "cancelled"


def test_an_approval_is_news_only_for_the_agent_that_waits(
    world: World, nova: Trader
) -> None:
    limit = {
        "asset": "EUR",
        "per_deal": "1500",
        "per_period": "3000",
        "approval_above": "10",
    }
    atlas = world.buyer(limits=[limit])
    before, others = atlas.news(), nova.news()
    deal = atlas.order(nova)
    assert atlas.propose(deal).status_code == 202
    helpers.ok(atlas.owner.approve(atlas, deal))
    news = atlas.news(before)
    assert [each["approved"] for each in news["deals"]] == [True]
    assert nova.news(others)["deals"] == []


def test_whoever_asks_for_the_first_time_hears_what_still_matters(
    world: World, atlas: Trader, nova: Trader
) -> None:
    old = atlas.order(nova)
    helpers.ok(atlas.propose(old))
    helpers.ok(atlas.withdraw(old))
    world.clock.advance(timedelta(days=8))
    over, still = atlas.order(nova), atlas.order(nova)
    for deal in (over, still):
        helpers.ok(atlas.propose(deal))
    helpers.ok(atlas.withdraw(over))
    first = nova.news()
    wanted = {still["id"]: "proposed", over["id"]: "cancelled"}
    assert _states(first) == wanted
    assert nova.news(first)["deals"] == []
    # A mark from another database, as after a restore, is like none.
    strange = {"mark": "0" * 16 + first["mark"][16:]}
    assert _states(nova.news(strange)) == wanted


def test_long_news_come_in_parts(atlas: Trader, nova: Trader) -> None:
    wanted: set[str] = set()
    for number in range(60):
        helpers.ok(atlas.write(nova, str(number)))
        deal = atlas.order(
            nova, quantity="1", unit_price={"amount": "1", "currency": "EUR"}
        )
        helpers.ok(atlas.propose(deal))
        wanted.add(deal["id"])
    first = nova.news()
    second = nova.news(first)
    assert first["more"]
    assert not second["more"]
    assert _states(first).keys() | _states(second).keys() == wanted
    assert helpers.texts([*first["messages"], *second["messages"]]) == [
        str(n) for n in range(60)
    ]


def test_nothing_is_missed_while_many_write_at_once(
    world: World, atlas: Trader, nova: Trader
) -> None:
    """A higher position must never become visible before a lower one."""
    writers = [atlas, world.buyer("vega"), world.buyer("rigel")]
    small = {"quantity": "1", "unit_price": {"amount": "1", "currency": "EUR"}}
    drafts = [
        (who, who.order(nova, **small)) for who in writers for _ in range(8)
    ]
    seen: list[str] = []
    deals: set[str] = set()
    mark = nova.news()

    def work(who: Trader, number: int, deal: Any) -> Any:
        helpers.ok(who.write(nova, f"{who.id} {number}"))
        return helpers.ok(who.sign(deal, StatementKind.PROPOSE))

    actions = [
        lambda w=w, n=n, d=d: work(w, n, d) for n, (w, d) in enumerate(drafts)
    ]

    def read() -> Any:
        nonlocal mark
        while len(seen) < len(drafts) or len(deals) < len(drafts):
            mark = nova.news(mark)
            seen.extend(helpers.texts(mark["messages"]))
            deals.update(_states(mark))
        return None

    helpers.together(*actions, read)
    assert sorted(seen) == sorted(
        f"{who.id} {n}" for n, (who, _) in enumerate(drafts)
    )
    assert deals == {deal["id"] for _, deal in drafts}


@pytest.mark.parametrize(
    "mark", ["", "x", "0.1.2", "0" * 16 + ".1.1111111111111111111"]
)
def test_marks_that_make_no_sense(atlas: Trader, mark: str) -> None:
    assert (
        helpers.problem(atlas.send("GET", f"/news?after={mark}")) == "invalid"
    )
