"""Agents, keys, mandates and logins."""

from datetime import datetime, timedelta
import time
from typing import Any

import pytest

from barter.protocol import key_claims
from barter.protocol.api import JoinCode, Label
from barter.protocol.changes import (
    AddAgent,
    AddStockSystem,
    GiveMandate,
    RemoveStockSystem,
    ReplaceLostKey,
)
from barter.protocol.ids import TemplateName
from barter.protocol.keys import PrivateKey
from barter.server.operations import agreements, catalog
from barter.server.storage import identity, log
from tests.helpers import EXCHANGE
from tests.server import helpers
from tests.server.helpers import ORDER, Answer, Person, Principal, Trader, World


def _replacement(
    trader: Trader, new: PrivateKey, approved_by: PrivateKey | None = None
) -> dict[str, object]:
    login, key = trader.login, new.public
    return {
        "key": key.model_dump(),
        "proof": key_claims.claim_key(new, EXCHANGE, login, key),
        "approval": key_claims.claim_key(
            approved_by or trader.key, EXCHANGE, login, key
        ),
    }


def _lost(
    trader: Trader, new: PrivateKey, signer: PrivateKey | None = None
) -> ReplaceLostKey:
    proof = key_claims.claim_key(
        signer or new, EXCHANGE, trader.login, new.public
    )
    return ReplaceLostKey(agent=trader.id, key=new.public, proof=proof)


def _add(name: str, code: JoinCode) -> AddAgent:
    return AddAgent(name=Label(name), code=code)


def test_a_key_can_only_be_registered_by_whoever_holds_it(
    world: World, atlas: Trader
) -> None:
    mine, other = PrivateKey.generate(), PrivateKey.generate()
    eve = Person(world.http, "eve-agent", world.token)

    def join(
        key: PrivateKey, signer: PrivateKey, login: str = "eve-agent"
    ) -> Answer:
        proof = key_claims.claim_key(signer, EXCHANGE, login, key.public)
        return eve.post(
            "/joins", {"key": key.public.model_dump(), "proof": proof}
        )

    assert helpers.problem(join(mine, other)) == "invalid"
    assert helpers.problem(join(mine, mine, login="someone-else")) == "invalid"
    assert (
        helpers.problem(eve.post("/joins", {"key": mine.public.model_dump()}))
        == "invalid"
    )
    code = JoinCode(helpers.ok(join(atlas.key, atlas.key)).json()["code"])
    assert (
        helpers.problem(atlas.owner.confirm(_add("eve", code))) == "key-in-use"
    )


def test_a_code_joins_one_login_once(world: World, atlas: Trader) -> None:
    owner, key = atlas.owner, PrivateKey.generate()
    old, code = world.join("new", key), world.join("new", key)
    page = helpers.ok(owner.open(_add("second", code))).text
    assert key.public.id in page
    assert code in page
    assert helpers.problem(owner.confirm(_add("second", old))) == "not-found"
    assert (
        helpers.problem(owner.confirm(AddStockSystem(code=code))) == "invalid"
    )
    helpers.ok(owner.confirm(_add("second", code)))
    assert helpers.problem(owner.confirm(_add("second", code))) == "not-found"
    again = Person(world.http, "new", world.token).post("/joins", {})
    assert helpers.problem(again) == "exists-already"

    stock = world.join("stock")
    assert helpers.problem(owner.confirm(_add("x", stock))) == "invalid"
    world.clock.advance(timedelta(minutes=15))
    assert (
        helpers.problem(owner.confirm(AddStockSystem(code=stock)))
        == "not-found"
    )


def test_a_routine_key_change_keeps_open_deals(
    world: World, atlas: Trader, nova: Trader
) -> None:
    deal = world.accepted(atlas, nova)
    new = PrivateKey.generate()
    alone = _replacement(nova, new, approved_by=new)
    assert (
        helpers.problem(nova.send("PUT", "/me/key", alone)) == "wrong-signature"
    )
    helpers.ok(nova.send("PUT", "/me/key", _replacement(nova, new)))
    second = atlas.order(nova, quantity="1")
    helpers.ok(atlas.propose(second))
    assert helpers.problem(nova.accept(second)) == "wrong-signature"
    old, nova.key = nova.key, new
    helpers.ok(nova.accept(second))
    assert helpers.ok(atlas.commit(deal)).json()["state"] == "committing"
    assert (
        helpers.problem(nova.send("PUT", "/me/key", _replacement(nova, old)))
        == "key-in-use"
    )


def test_a_revoked_key_stops_everything_until_the_principal_adds_one(
    world: World, atlas: Trader, nova: Trader
) -> None:
    signed, offered = (
        world.accepted(atlas, nova),
        atlas.order(nova, quantity="1"),
    )
    helpers.ok(atlas.propose(offered))
    helpers.ok(nova.owner.revoke(nova, "key"))
    seen = atlas.get(f"/transactions/{signed['id']}")
    assert (seen["state"], seen["reason"]) == ("cancelled", "key-revoked")
    assert atlas.state(offered) == "proposed"
    assert helpers.problem(nova.accept(offered)) == "wrong-signature"

    new = PrivateKey.generate()
    body = _replacement(nova, new)
    assert (
        helpers.problem(nova.send("PUT", "/me/key", body)) == "wrong-signature"
    )
    assert helpers.problem(atlas.owner.confirm(_lost(nova, new))) == "not-found"
    helpers.ok(nova.owner.confirm(_lost(nova, new)))
    nova.key = new
    helpers.ok(nova.accept(offered))


def test_a_new_mandate_replaces_the_old_one_but_not_what_was_used(
    atlas: Trader, nova: Trader
) -> None:
    helpers.ok(atlas.propose(atlas.order(nova)))
    old = atlas.mandate
    limits = [{"asset": "EUR", "per_deal": "1500", "per_period": "2000"}]
    atlas.owner.give_mandate(atlas, limits=limits)
    second = atlas.order(nova)
    assert helpers.problem(atlas.propose(second)) == "mandate-does-not-allow-it"
    atlas.mandate = old
    assert helpers.problem(atlas.propose(second)) == "mandate-does-not-allow-it"
    assert (
        atlas.get("/me/mandate")["mandate"]["limits"][0]["per_period"] == "2000"
    )


def test_an_agent_hears_which_of_its_own_limits_is_in_the_way(
    atlas: Trader, nova: Trader
) -> None:
    def refusal(answer: Answer) -> str:
        assert helpers.problem(answer) == "mandate-does-not-allow-it"
        return answer.json()["title"]

    def limit(per_deal: str, per_period: str) -> list[dict[str, str]]:
        return [
            {"asset": "EUR", "per_deal": per_deal, "per_period": per_period}
        ]

    atlas.owner.give_mandate(atlas, limits=limit("100", "2000"))
    assert "at most 100 EUR, and this one counts for 1350" in refusal(
        atlas.propose(atlas.order(nova))
    )
    atlas.owner.give_mandate(atlas, limits=limit("1500", "2000"))
    helpers.ok(atlas.propose(atlas.order(nova)))
    told = refusal(atlas.propose(atlas.order(nova)))
    assert "at most 2000 EUR" in told
    assert "already count for 1350" in told
    atlas.owner.give_mandate(atlas, limits=[])
    assert "does not cover EUR" in refusal(atlas.propose(atlas.order(nova)))


def test_an_agent_sees_how_much_of_its_limits_is_used(
    atlas: Trader, nova: Trader
) -> None:
    def used(trader: Trader) -> list[dict[str, str]]:
        return trader.get("/me/mandate")["used"]

    assert used(atlas) == []
    offer = atlas.order(nova)
    assert used(atlas) == []  # A draft is not signed yet.
    helpers.ok(atlas.propose(offer))
    assert used(atlas) == [{"asset": "EUR", "amount": "1350"}]
    assert used(nova) == []  # It has only received an offer.
    helpers.ok(nova.accept(offer))
    assert used(nova) == used(atlas)

    lower = [{"asset": "EUR", "per_deal": "100", "per_period": "100"}]
    atlas.owner.give_mandate(atlas, limits=lower)
    assert used(atlas) == [{"asset": "EUR", "amount": "1350"}]
    helpers.ok(atlas.withdraw(offer))
    assert used(atlas) == used(nova) == []


def test_a_new_period_starts_with_nothing_used(
    world: World, atlas: Trader, nova: Trader
) -> None:
    helpers.ok(atlas.propose(atlas.order(nova)))
    ends = datetime.fromisoformat(atlas.get("/me/mandate")["period_ends"])
    world.clock.advance(ends - world.clock() - timedelta(seconds=1))
    assert atlas.get("/me/mandate")["used"]
    world.clock.advance(timedelta(seconds=1))
    mine = atlas.get("/me/mandate")
    assert mine["used"] == []
    assert datetime.fromisoformat(mine["period_ends"]) > ends


def test_the_initiator_does_not_hear_the_limits_of_the_other_party(
    world: World, atlas: Trader, nova: Trader
) -> None:
    deal = world.accepted(atlas, nova)
    limits = [{"asset": "EUR", "per_deal": "123", "per_period": "456"}]
    nova.owner.give_mandate(nova, limits=limits)
    ended = helpers.ok(atlas.commit(deal))
    # The whole reason: no limit, and not whose mandate it was.
    assert ended.json()["reason"] == "mandate-does-not-allow-it"


def test_the_exchange_fills_in_whose_mandate_it_is(
    atlas: Trader, nova: Trader
) -> None:
    def give(owner: Principal, mandate: dict[str, Any]) -> Answer:
        return owner.confirm(GiveMandate(agent=atlas.id, mandate=mandate))

    mandate = atlas.get("/me/mandate")["mandate"]
    assert helpers.problem(give(atlas.owner, mandate)) == "invalid"
    assert helpers.problem(give(atlas.owner, {})) == "invalid"
    mine = {
        k: v
        for k, v in mandate.items()
        if k not in {"id", "agent", "principal", "salt"}
    }
    assert helpers.problem(give(nova.owner, mine)) == "not-found"
    helpers.ok(give(atlas.owner, mine))


def test_a_revoked_mandate_cancels_what_was_signed(
    world: World, atlas: Trader, nova: Trader
) -> None:
    deal = world.accepted(atlas, nova)
    helpers.ok(atlas.owner.revoke(atlas, "mandate"))
    assert (
        nova.get(f"/transactions/{deal['id']}")["reason"] == "mandate-revoked"
    )
    assert (
        helpers.problem(atlas.propose(atlas.order(nova)))
        == "mandate-does-not-allow-it"
    )
    assert helpers.problem(atlas.send("GET", "/me/mandate")) == "not-found"


def test_sensitive_changes_need_a_recent_login(
    world: World, atlas: Trader
) -> None:
    stale = Principal(
        world.http,
        atlas.owner.login,
        lambda login: world.token(login, auth_time=1),
        atlas.owner.id,
    )
    unknown = Principal(
        world.http,
        atlas.owner.login,
        lambda login: world.token(login, auth_time=None),
        atlas.owner.id,
    )
    for person in (stale, unknown):
        assert helpers.problem(person.issue("sensor", "1")) == "log-in-again"
        assert helpers.problem(person.revoke(atlas, "key")) == "log-in-again"


def test_each_login_can_do_only_its_own_job(
    world: World, atlas: Trader, nova: Trader
) -> None:
    code = world.join("stock-system")
    assert helpers.ok(nova.owner.confirm(AddStockSystem(code=code))).json() == {
        "Login": "stock-system"
    }
    system = Person(world.http, "stock-system", world.token)

    def issue(person: Person) -> Answer:
        units = {
            "change": "issue",
            "asset": "sensor",
            "quantity": "5",
            "account": "main",
        }
        return person.post(
            "/assets", units | {"request": f"r{time.monotonic_ns()}"}
        )

    helpers.ok(issue(system))
    assert nova.balance("sensor") == ("105", "0")
    assert helpers.problem(system.send("GET", "/transactions")) == "not-allowed"
    # Not even with a new login: an agent on the owner's machine could have
    # asked for it.
    for person in (nova.owner, nova):
        assert helpers.problem(issue(person)) == "not-allowed"
    assert (
        helpers.problem(atlas.owner.send("GET", "/transactions"))
        == "not-allowed"
    )
    for login in ("stock-system", atlas.login):
        other = Principal(world.http, login, world.token, atlas.owner.id)
        assert (
            helpers.problem(other.revoke(atlas, "mandate")) == "not-registered"
        )

    remove = RemoveStockSystem(login=Label("stock-system"))
    assert helpers.problem(atlas.owner.confirm(remove)) == "not-found"
    helpers.ok(nova.owner.confirm(remove))
    assert helpers.problem(issue(system)) == "not-registered"


def test_an_issuer_controls_only_its_own_units(
    world: World, atlas: Trader, nova: Trader
) -> None:
    fixed = {"asset": "sensor", "request": "fixed"}
    helpers.ok(atlas.owner.issue("sensor", "7"))
    assert (
        helpers.problem(atlas.owner.issue("sensor", "7", owner=nova.owner.id))
        == "invalid"
    )
    assert [row["total"] for row in nova.get("/balances")] == ["100"]
    taken = world.operator.issue(
        "credits", "7", change="remove", owner=atlas.owner.id
    )
    assert helpers.problem(taken) == "invalid"
    assert (
        helpers.problem(
            world.operator.issue("credits", "1", owner="prn_nobody")
        )
        == "invalid"
    )
    assert helpers.problem(atlas.owner.issue("sensor", "0")) == "invalid"
    helpers.ok(atlas.owner.issue("big", "9" * 30))
    assert helpers.problem(atlas.owner.issue("big", "1")) == "invalid"
    helpers.ok(atlas.owner.issue(**fixed, quantity="1"))
    assert (
        helpers.problem(atlas.owner.issue(**fixed, quantity="2"))
        == "request-id-reused"
    )


def test_a_disabled_template_refuses_new_deals(
    world: World, atlas: Trader, nova: Trader
) -> None:
    open_, done = (
        world.accepted(atlas, nova),
        world.accepted(atlas, nova, quantity="1"),
    )
    helpers.ok(atlas.commit(done))
    name = TemplateName("purchase-order")
    assert catalog.disable(world.exchange, name, 1) == 1
    assert (
        atlas.get(f"/transactions/{open_['id']}")["reason"]
        == "template-disabled"
    )
    assert atlas.state(done) == "committing"
    others = {"seller": nova.id}
    assert (
        helpers.problem(atlas.draft("purchase-order", ORDER, others=others))
        == "invalid"
    )
    assert "purchase-order" not in {t["name"] for t in atlas.get("/templates")}
    with pytest.raises(catalog.CatalogError):
        catalog.disable(world.exchange, name, 9)


def test_catalog_shows_what_an_agent_needs(
    world: World, atlas: Trader, nova: Trader
) -> None:
    order = next(
        t for t in atlas.get("/templates") if t["name"] == "purchase-order"
    )
    assert order["roles"] == ["buyer", "seller"]
    assert order["terms"]["properties"].keys() == {
        "item",
        "quantity",
        "unit_price",
    }
    assert {agent["id"] for agent in atlas.get("/agents")} == {
        atlas.id,
        nova.id,
    }
    assert (
        atlas.get("/exchange")["key"] == world.exchange.key.public.model_dump()
    )


def test_open_deals_are_limited_per_agent(
    world: World, atlas: Trader, nova: Trader
) -> None:
    object.__setattr__(world.exchange, "open_deals_per_agent", 2)
    first = atlas.order(nova)
    atlas.order(nova)
    others = {"seller": nova.id}
    assert (
        helpers.problem(atlas.draft("purchase-order", ORDER, others=others))
        == "too-many-open"
    )
    helpers.ok(nova.draft("listing", {"item": "sensor"}))
    helpers.ok(atlas.post(f"/transactions/{first['id']}/discard", {}))
    atlas.order(nova)


def test_the_log_says_who_changed_what_but_nothing_readable(
    world: World, atlas: Trader, nova: Trader
) -> None:
    deal = world.accepted(atlas, nova)
    helpers.ok(atlas.commit(deal))
    world.clock.advance(timedelta(days=1))
    entries = world.exchange.database.run(
        lambda connection: list(log.read(connection, 10**6))
    )
    kinds = {entry.kind for entry in entries}
    assert kinds == {
        "template-published",
        "principal-added",
        "key-added",
        "mandate-given",
        "asset-changed",
        "transaction",
    }
    everything = " ".join(entry.model_dump_json() for entry in entries)
    for secret in ("sensor", '"1350"', "budget", "atlas-agent", "nova-owner"):
        assert secret not in everything
    states = [
        entry.body["state"]
        for entry in entries
        if entry.body.get("transaction") == deal["id"]
    ]
    assert states == ["proposed", "accepted", "committing"]


def test_replacing_a_lost_key_cancels_what_the_old_one_signed(
    world: World, atlas: Trader, nova: Trader
) -> None:
    deal = world.accepted(atlas, nova)
    new = PrivateKey.generate()
    assert (
        helpers.problem(nova.owner.confirm(_lost(nova, new, signer=nova.key)))
        == "invalid"
    )
    assert atlas.state(deal) == "accepted"
    helpers.ok(nova.owner.confirm(_lost(nova, new)))
    assert atlas.get(f"/transactions/{deal['id']}")["reason"] == "key-revoked"
    helpers.ok(nova.owner.confirm(_lost(nova, new)))


def test_a_server_that_stops_while_revoking_leaves_nothing_valid(
    world: World, atlas: Trader, nova: Trader, monkeypatch: pytest.MonkeyPatch
) -> None:
    late, waiting = (
        world.accepted(atlas, nova),
        world.accepted(atlas, nova, quantity="1"),
    )
    with monkeypatch.context() as patch:
        patch.setattr(agreements, "cancel_each", _stop)
        assert nova.owner.revoke(nova, "mandate").status_code == 500
    assert helpers.ok(atlas.commit(late)).json()["state"] == "cancelled"
    nova.owner.give_mandate(nova)
    assert (
        helpers.ok(atlas.send("GET", f"/transactions/{waiting['id']}")).json()[
            "state"
        ]
        == "cancelled"
    )


def test_a_slow_revocation_does_not_end_a_newer_one(
    world: World, atlas: Trader, nova: Trader, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.accepted(atlas, nova)
    late: list[dict[str, Any]] = []
    cancel_each = agreements.cancel_each

    def slowly(*arguments: Any, **more: Any) -> int:
        cancelled = cancel_each(*arguments, **more)
        if not late:
            late.append({})
            # Meanwhile another request finishes it, and more is signed.
            nova.owner.give_mandate(nova)
            late[0] = world.accepted(atlas, nova)
            with world.exchange.database.engine.begin() as connection:
                identity.retire_mandate(connection, nova.id)
                identity.start_revoking(connection, nova.id, "mandate-revoked")
        return cancelled

    monkeypatch.setattr(agreements, "cancel_each", slowly)
    helpers.ok(nova.owner.revoke(nova, "mandate"))
    assert atlas.state(late[0]) == "cancelled"


def _stop(*_: object) -> int:
    raise RuntimeError("the server stopped")


def test_adding_a_principal_again_returns_the_same_one(world: World) -> None:
    assert world.principal("bob").id == world.principal("bob").id
