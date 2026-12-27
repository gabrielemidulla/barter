"""The page where an owner confirms a change."""

from datetime import timedelta
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
import pytest

from tests.server import helpers
from tests.server.helpers import Trader, World
from transactor.core.deal import Condition, EscrowRule
from transactor.core.ledger import AccountId, AssetId
from transactor.protocol import changes, key_claims
from transactor.protocol.amounts import Amount
from transactor.protocol.api import ApproveTransaction, Label
from transactor.protocol.changes import (
    AddAgent,
    AddStockSystem,
    ApproveDeal,
    Change,
    GiveMandate,
    ReplaceLostKey,
    ReviewDeals,
    Revoke,
)
from transactor.protocol.ids import AccountName, AgentId, AssetName, PrincipalId
from transactor.protocol.keys import PrivateKey
from transactor.server.api.routes import confirm
from transactor.server.operations import confirmations, people

MANDATE: dict[str, Any] = {
    "templates": ["purchase-order"],
    "counterparties": ["prn_only"],
    "limits": [
        {
            "currency": "USD",
            "per_deal": "7",
            "per_period": "77",
            "approval_above": "5",
        }
    ],
    "period": "week",
    "expires_at": "2027-01-02T00:00:00.000000Z",
}
FAST = settings(
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)


def test_nothing_changes_before_the_button_is_pressed(atlas: Trader) -> None:
    page = helpers.ok(atlas.owner.open(Revoke(agent=atlas.id, item="mandate")))
    assert atlas.id in page.text
    assert atlas.get("/me/mandate")
    helpers.ok(
        atlas.http.post("/confirm", data={"ticket": helpers.tickets(page)[0]})
    )
    assert helpers.problem(atlas.send("GET", "/me/mandate")) == "not-found"


def test_the_login_page_asks_for_the_password_every_time(
    world: World, atlas: Trader
) -> None:
    link = changes.confirm_link("", Revoke(agent=atlas.id, item="key"))
    answer = world.http.get(link)
    assert answer.status_code == 303
    asked = parse_qs(urlsplit(answer.headers["location"]).query)
    assert (asked["prompt"], asked["max_age"]) == (["login"], ["0"])
    assert asked["code_challenge_method"] == ["S256"]
    cookie = answer.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie


def test_an_agent_cannot_finish_its_owners_login(
    world: World, atlas: Trader
) -> None:
    """It opens a link itself.

    It gives its owner only the address of the login page.
    """
    started = world.http.get(changes.confirm_link("", ReviewDeals()))
    login = helpers.logged_in(started, world.token(atlas.owner.login))
    with httpx2.Client(base_url=world.http.base_url) as owners_browser:
        page = owners_browser.get("/confirm/login", params=login)
        assert helpers.problem(helpers.as_json(page)) == "expired"
        assert "tell nobody this address" in page.text
    # Now the agent finds the address, for example in the browser's history. It
    # is too late.
    assert (
        helpers.problem(
            helpers.as_json(world.http.get("/confirm/login", params=login))
        )
        == "login-needed"
    )


def test_a_login_works_once(world: World, atlas: Trader) -> None:
    started = world.http.get(changes.confirm_link("", ReviewDeals()))
    login = helpers.logged_in(started, world.token(atlas.owner.login))
    page = helpers.ok(world.http.get("/confirm/login", params=login))
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["referrer-policy"] == "no-referrer"
    assert (
        helpers.problem(
            helpers.as_json(world.http.get("/confirm/login", params=login))
        )
        == "expired"
    )


def test_only_the_exchange_makes_tickets_and_only_for_owners(
    world: World, atlas: Trader, nova: Trader
) -> None:
    """Even an impossible ticket does not reach another owner's agent.

    This is a ticket that should never exist.
    """
    key, purpose = (
        world.exchange.key,
        confirm._PURPOSE,  # pyright: ignore[reportPrivateUsage]
    )
    new = PrivateKey.generate()
    proof = key_claims.claim_key(
        new, world.exchange.id, atlas.login, new.public
    )

    def press(
        signer: PrivateKey, purpose: str, change: Change, login: str
    ) -> str:
        ticket = confirm._Ticket(  # pyright: ignore[reportPrivateUsage]
            login=login,
            change=change,
            expires_at=world.clock() + timedelta(minutes=1),
        )
        data = {"ticket": signer.sign(ticket, purpose)}
        return helpers.problem(
            helpers.as_json(world.http.post("/confirm", data=data))
        )

    revoke = Revoke(agent=atlas.id, item="key")
    assert press(new, purpose, revoke, atlas.owner.login) == "invalid"
    assert (
        press(key, "transactor-receipt+jws", revoke, atlas.owner.login)
        == "invalid"
    )
    changes: list[Change] = [
        revoke,
        GiveMandate(agent=atlas.id, mandate=MANDATE),
        ReplaceLostKey(agent=atlas.id, key=new.public, proof=proof),
    ]
    for change in changes:
        assert press(key, purpose, change, nova.owner.login) == "not-found"
    assert atlas.propose(atlas.order(nova)).status_code == 200


def test_a_form_with_too_many_fields(world: World) -> None:
    fields = {f"field{number}": "x" for number in range(9)}
    assert (
        helpers.problem(
            helpers.as_json(world.http.post("/confirm", data=fields))
        )
        == "invalid"
    )


def test_pressing_twice_is_explained(world: World, atlas: Trader) -> None:
    code = world.join("new", PrivateKey.generate())
    page = helpers.ok(atlas.owner.open(AddAgent(code=code, name=Label("new"))))
    data = {"ticket": helpers.tickets(page)[0]}
    helpers.ok(world.http.post("/confirm", data=data))
    again = world.http.post("/confirm", data=data)
    assert again.status_code == 404
    assert "used already" in again.text


def test_warnings_that_an_owner_needs(world: World, atlas: Trader) -> None:
    agent = AddAgent(
        code=world.join("new", PrivateKey.generate()), name=Label("new")
    )
    assert "Continue only if" in helpers.ok(atlas.owner.open(agent)).text
    system = AddStockSystem(code=world.join("warehouse"))
    assert "Continue only if" in helpers.ok(atlas.owner.open(system)).text
    new = PrivateKey.generate()
    proof = key_claims.claim_key(
        new, world.exchange.id, atlas.login, new.public
    )
    lost = ReplaceLostKey(agent=atlas.id, key=new.public, proof=proof)
    assert "Continue only if" in helpers.ok(atlas.owner.open(lost)).text
    mandate = GiveMandate(
        agent=atlas.id, mandate={**MANDATE, "limits": list[Any]()}
    )
    page = helpers.ok(atlas.owner.open(mandate)).text
    assert "cannot commit any money" in page
    assert "such as stock, have no limit" in page


def test_a_link_to_one_deal_works_among_many(
    world: World, nova: Trader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(people, "_ON_ONE_PAGE", 1)
    limit = {
        "currency": "EUR",
        "per_deal": "1500",
        "per_period": "3000",
        "approval_above": "9",
    }
    atlas = world.buyer(limits=[limit])
    first = atlas.order(nova)
    second = atlas.order(nova)
    for deal in (first, second):
        assert atlas.propose(deal).status_code == 202
    assert atlas.owner.waiting() != [second["id"]]
    helpers.ok(atlas.owner.approve(atlas, second))
    assert atlas.propose(second).status_code == 200
    helpers.ok(atlas.withdraw(second))
    third = atlas.order(
        nova, link={"kind": "replaces", "transaction": second["id"]}
    )
    assert atlas.propose(third).status_code == 202
    wanted = ApproveTransaction(
        transaction=third["id"], agent=atlas.id, envelope=atlas.hash(third)
    )
    page = helpers.ok(atlas.owner.open(ApproveDeal(deal=wanted)))
    assert f"replaces {second['id']}" in page.text


def test_escrow_and_conditions_are_explained() -> None:
    names = {"prn_a": "you", "prn_b": "the seller"}
    coin = AssetId(issuer=PrincipalId("prn_b"), name=AssetName("coin"))
    rule = EscrowRule(signers=(PrincipalId("prn_b"),), to=PrincipalId("prn_b"))
    condition = Condition(
        agent=AgentId("agt_a"),
        account=AccountId(owner=PrincipalId("prn_a"), name=AccountName("main")),
        asset=coin,
        at_least=Amount.parse("5"),
    )
    release = confirmations._release(rule, names)  # pyright: ignore[reportPrivateUsage]
    assert (
        release
        == " It goes to escrow. the seller can release it to the seller."
    )
    words = confirmations._condition(condition, names)  # pyright: ignore[reportPrivateUsage]
    assert (
        words == "you (main) must have at least 5 coin (issued by the seller)."
    )


def test_a_ticket_works_for_five_minutes_and_cannot_be_made_up(
    world: World, atlas: Trader, nova: Trader
) -> None:
    [ticket] = helpers.tickets(
        helpers.ok(atlas.owner.open(Revoke(agent=atlas.id, item="key")))
    )

    def press(value: str) -> str:
        return helpers.problem(
            helpers.as_json(world.http.post("/confirm", data={"ticket": value}))
        )

    head, body, signature = ticket.split(".")
    assert press("") == "invalid"
    assert press(f"{head}.{body}.{signature[::-1]}") == "invalid"
    # Signed by the exchange, but as a receipt.
    deal = world.accepted(atlas, nova)
    helpers.ok(atlas.withdraw(deal))
    assert (
        press(atlas.get(f"/transactions/{deal['id']}/receipt")["token"])
        == "invalid"
    )
    world.clock.advance(timedelta(minutes=5))
    assert press(ticket) == "expired"
    assert atlas.get("/me")["id"] == atlas.id


def test_text_on_the_page_is_only_text(world: World, atlas: Trader) -> None:
    code = world.join("new", PrivateKey.generate())
    name = Label('<script>alert(1)</script>"><b>')
    page = helpers.ok(atlas.owner.open(AddAgent(code=code, name=name)))
    assert "<script" not in page.text
    assert "&lt;script&gt;" in page.text
    policy = page.headers["content-security-policy"]
    assert "default-src 'none'" in policy
    assert "frame-ancestors 'none'" in policy


def test_the_owner_sees_every_part_of_a_mandate_and_the_old_one(
    atlas: Trader,
) -> None:
    page = helpers.ok(
        atlas.owner.open(GiveMandate(agent=atlas.id, mandate=MANDATE))
    ).text
    for part in (
        "purchase-order",
        "prn_only",
        "USD",
        "7 for each deal",
        "77 for each week",
    ):
        assert part in page
    assert "asking you above 5" in page
    assert "2 January 2027, 00:00 UTC" in page
    assert "Until now: limit in eur" in page


def test_the_owner_sees_every_part_of_a_deal(
    world: World, nova: Trader
) -> None:
    limit = {
        "currency": "EUR",
        "per_deal": "1500",
        "per_period": "3000",
        "approval_above": "9",
    }
    atlas = world.buyer(limits=[limit])
    first, second = atlas.order(nova), atlas.order(nova, quantity="3")
    for deal in (first, second):
        assert atlas.propose(deal).status_code == 202
    page = helpers.ok(atlas.owner.open(ReviewDeals()))
    assert len(helpers.tickets(page)) == 2
    for part in (
        "1350 EUR",
        "81 EUR",
        "unit_price.amount",
        nova.id,
        "cannot be undone",
    ):
        assert part in page.text
    # The button belongs to one deal only.
    helpers.ok(
        world.http.post("/confirm", data={"ticket": helpers.tickets(page)[1]})
    )
    assert atlas.propose(first).status_code == 202
    assert atlas.propose(second).status_code == 200
    helpers.ok(atlas.withdraw(second))
    third = atlas.order(
        nova, link={"kind": "replaces", "transaction": second["id"]}
    )
    assert atlas.propose(third).status_code == 202
    wanted = ApproveTransaction(
        transaction=third["id"], agent=atlas.id, envelope=atlas.hash(third)
    )
    page = helpers.ok(atlas.owner.open(ApproveDeal(deal=wanted)))
    assert f"replaces {second['id']}" in page.text


def test_a_party_cannot_write_words_that_look_like_ours(
    world: World, nova: Trader
) -> None:
    limit = {
        "currency": "EUR",
        "per_deal": "1500",
        "per_period": "3000",
        "approval_above": "9",
    }
    atlas = world.buyer(limits=[limit])
    assert atlas.propose(atlas.order(nova)).status_code == 202
    page = helpers.ok(atlas.owner.open(ReviewDeals())).text
    assert "from you (main) to you (spent)" in page
    assert "from: you, to: the seller" in page
    assert "item: “sensor”" in page
    trick = confirmations._quoted("x”, to: you")  # pyright: ignore[reportPrivateUsage]
    assert trick == '“x", to: you”'


def test_a_stranger_learns_only_their_own_id(world: World) -> None:
    stranger = world.principal("known")
    stranger.login = "unknown-person"
    assert helpers.problem(stranger.open(ReviewDeals())) == "not-registered"


@FAST
@given(
    text=st.text(max_size=300) | st.binary(max_size=300).map(lambda b: b.hex())
)
def test_nonsense_never_crashes_the_page(world: World, text: str) -> None:
    for answer in (
        world.http.get("/confirm", params={"change": text}),
        world.http.get("/confirm/login", params={"state": text, "code": text}),
        world.http.post("/confirm", data={"ticket": text}),
        world.http.post("/confirm", content=text.encode()),
    ):
        assert 400 <= answer.status_code < 500
        assert re.search('id="problem"', answer.text)
