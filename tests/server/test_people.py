"""Agents, keys, mandates and logins."""

from datetime import timedelta

import pytest

from tests.kit import EXCHANGE
from tests.server.kit import ORDER, Answer, Person, Principal, Trader, World, ok, problem
from transactor.protocol.key_claims import claim_key
from transactor.protocol.keys import PrivateKey
from transactor.server.operations import agreements
from transactor.server.storage import log


def _replacement(trader: Trader, new: PrivateKey, *, approve: bool) -> dict[str, object]:
    login, key = trader.login, new.public
    return {
        "key": key.model_dump(),
        "proof": claim_key(new, EXCHANGE, login, key),
        "approval": claim_key(trader.key, EXCHANGE, login, key) if approve else None,
    }


def test_a_key_can_only_be_registered_by_whoever_holds_it(world: World, atlas: Trader) -> None:
    mine, other = PrivateKey.generate(), PrivateKey.generate()
    eve = Person(world.http, "eve-agent", world.token)

    def join(key: PrivateKey, signer: PrivateKey, login: str = "eve-agent") -> Answer:
        proof = claim_key(signer, EXCHANGE, login, key.public)
        return eve.post("/joins", {"key": key.public.model_dump(), "proof": proof})

    assert problem(join(mine, other)) == "invalid"
    assert problem(join(mine, mine, login="someone-else")) == "invalid"
    assert problem(eve.post("/joins", {"key": mine.public.model_dump()})) == "invalid"
    code = ok(join(atlas.key, atlas.key)).json()["code"]
    assert problem(atlas.owner.post("/agents", {"name": "eve", "code": code})) == "key-in-use"


def test_a_code_joins_one_login_once(world: World, atlas: Trader) -> None:
    owner, key = atlas.owner, PrivateKey.generate()
    old, code = world.join("new", key), world.join("new", key)
    seen = owner.get(f"/joins/{code}")
    assert seen["key"] == key.public.id
    body = {"name": "second", "code": code}
    assert problem(owner.post("/agents", body | {"code": old})) == "not-found"
    assert problem(owner.post("/inventory-logins", {"code": code})) == "invalid"
    ok(owner.post("/agents", body))
    assert problem(owner.post("/agents", body)) == "not-found"
    again = Person(world.http, "new", world.token).post("/joins", {})
    assert problem(again) == "exists-already"

    stock = world.join("stock")
    assert problem(owner.post("/agents", {"name": "x", "code": stock})) == "invalid"
    world.clock.advance(timedelta(minutes=15))
    assert problem(owner.post("/inventory-logins", {"code": stock})) == "not-found"


def test_a_routine_key_change_keeps_open_deals(world: World, atlas: Trader, nova: Trader) -> None:
    deal = world.accepted(atlas, nova)
    new = PrivateKey.generate()
    alone = _replacement(nova, new, approve=False)
    assert problem(nova.send("PUT", "/me/key", alone)) == "wrong-signature"
    ok(nova.send("PUT", "/me/key", _replacement(nova, new, approve=True)))
    second = atlas.order(nova, quantity="1")
    ok(atlas.propose(second))
    assert problem(nova.accept(second)) == "wrong-signature"
    old, nova.key = nova.key, new
    ok(nova.accept(second))
    assert ok(atlas.commit(deal)).json()["state"] == "committing"
    assert (
        problem(nova.send("PUT", "/me/key", _replacement(nova, old, approve=True))) == "key-in-use"
    )


def test_a_revoked_key_stops_everything_until_the_principal_adds_one(
    world: World, atlas: Trader, nova: Trader
) -> None:
    signed, offered = world.accepted(atlas, nova), atlas.order(nova, quantity="1")
    ok(atlas.propose(offered))
    ok(nova.owner.send("DELETE", f"/agents/{nova.id}/key"))
    seen = atlas.get(f"/transactions/{signed['id']}")
    assert (seen["state"], seen["reason"]) == ("cancelled", "key-revoked")
    assert atlas.state(offered) == "proposed"
    assert problem(nova.accept(offered)) == "wrong-signature"

    new = PrivateKey.generate()
    body = _replacement(nova, new, approve=True)
    assert problem(nova.send("PUT", "/me/key", body)) == "wrong-signature"
    path = f"/agents/{nova.id}/key"
    assert problem(atlas.owner.send("PUT", path, body)) == "not-found"
    ok(nova.owner.send("PUT", path, body))
    nova.key = new
    ok(nova.accept(offered))


def test_a_new_mandate_replaces_the_old_one_but_not_what_was_used(
    atlas: Trader, nova: Trader
) -> None:
    ok(atlas.propose(atlas.order(nova)))
    old = atlas.mandate
    limits = [{"currency": "EUR", "per_deal": "1500", "per_period": "2000"}]
    atlas.owner.give_mandate(atlas, limits=limits)
    second = atlas.order(nova)
    assert problem(atlas.propose(second)) == "mandate-does-not-allow-it"
    atlas.mandate = old
    assert problem(atlas.propose(second)) == "mandate-does-not-allow-it"
    assert atlas.get("/me/mandate")["mandate"]["limits"][0]["per_period"] == "2000"


def test_the_exchange_fills_in_whose_mandate_it_is(atlas: Trader, nova: Trader) -> None:
    path = f"/agents/{atlas.id}/mandate"
    mandate = atlas.get("/me/mandate")["mandate"]
    assert problem(atlas.owner.send("PUT", path, {"mandate": mandate})) == "invalid"
    assert problem(atlas.owner.send("PUT", path, {"mandate": {}})) == "invalid"
    mine = {k: v for k, v in mandate.items() if k not in {"id", "agent", "principal", "salt"}}
    assert problem(nova.owner.send("PUT", path, {"mandate": mine})) == "not-found"
    ok(atlas.owner.send("PUT", path, {"mandate": mine}))


def test_a_revoked_mandate_cancels_what_was_signed(
    world: World, atlas: Trader, nova: Trader
) -> None:
    deal = world.accepted(atlas, nova)
    ok(atlas.owner.send("DELETE", f"/agents/{atlas.id}/mandate"))
    assert nova.get(f"/transactions/{deal['id']}")["reason"] == "mandate-revoked"
    assert problem(atlas.propose(atlas.order(nova))) == "mandate-does-not-allow-it"
    assert problem(atlas.send("GET", "/me/mandate")) == "not-found"


def test_sensitive_changes_need_a_recent_login(world: World, atlas: Trader) -> None:
    stale = Principal(
        world.http, atlas.owner.login, lambda login: world.token(login, auth_time=1), atlas.owner.id
    )
    unknown = Principal(
        world.http,
        atlas.owner.login,
        lambda login: world.token(login, auth_time=None),
        atlas.owner.id,
    )
    for person in (stale, unknown):
        assert person.get("/approvals") == []
        assert problem(person.issue("sensor", "1")) == "log-in-again"
        assert problem(person.send("DELETE", f"/agents/{atlas.id}/key")) == "log-in-again"


def test_each_login_can_do_only_its_own_job(world: World, atlas: Trader, nova: Trader) -> None:
    body = {"code": world.join("stock-system")}
    assert ok(nova.owner.post("/inventory-logins", body)).json() == {"login": "stock-system"}
    system = Principal(
        world.http, "stock-system", lambda login: world.token(login, auth_time=None), nova.owner.id
    )
    ok(system.issue("sensor", "5"))
    assert nova.balance("sensor") == ("105", "0")
    assert problem(system.send("DELETE", f"/agents/{nova.id}/key")) == "not-allowed"
    assert problem(system.send("GET", "/transactions")) == "not-allowed"
    assert problem(atlas.send("DELETE", f"/agents/{atlas.id}/mandate")) == "not-allowed"
    assert problem(atlas.owner.send("GET", "/transactions")) == "not-allowed"
    assert problem(atlas.owner.post("/principals", {"login": "x"})) == "not-allowed"
    disable = {"name": "purchase-order", "version": 1}
    assert problem(atlas.owner.post("/templates/disable", disable)) == "not-allowed"

    path, body = "/inventory-logins/remove", {"login": "stock-system"}
    assert problem(atlas.owner.post(path, body)) == "not-found"
    ok(nova.owner.post(path, body))
    assert problem(system.issue("sensor", "5")) == "not-registered"


def test_an_issuer_controls_only_its_own_units(world: World, atlas: Trader, nova: Trader) -> None:
    fixed = {"asset": "sensor", "request": "fixed"}
    ok(atlas.owner.issue("sensor", "7"))
    assert problem(atlas.owner.issue("sensor", "7", owner=nova.owner.id)) == "invalid"
    assert [row["total"] for row in nova.get("/balances")] == ["100"]
    taken = world.operator.issue("credits", "7", change="remove", owner=atlas.owner.id)
    assert problem(taken) == "invalid"
    assert problem(world.operator.issue("credits", "1", owner="prn_nobody")) == "invalid"
    assert problem(atlas.owner.issue("sensor", "0")) == "invalid"
    ok(atlas.owner.issue("big", "9" * 30))
    assert problem(atlas.owner.issue("big", "1")) == "invalid"
    ok(atlas.owner.issue(**fixed, quantity="1"))
    assert problem(atlas.owner.issue(**fixed, quantity="2")) == "request-id-reused"


def test_a_disabled_template_refuses_new_deals(world: World, atlas: Trader, nova: Trader) -> None:
    open_, done = world.accepted(atlas, nova), world.accepted(atlas, nova, quantity="1")
    ok(atlas.commit(done))
    body = {"name": "purchase-order", "version": 1}
    assert ok(world.operator.post("/templates/disable", body)).json() == {"cancelled": 1}
    assert atlas.get(f"/transactions/{open_['id']}")["reason"] == "template-disabled"
    assert atlas.state(done) == "committing"
    others = {"seller": nova.id}
    assert problem(atlas.draft("purchase-order", ORDER, others=others)) == "invalid"
    assert "purchase-order" not in {t["name"] for t in atlas.get("/templates")}
    missing = {"name": "purchase-order", "version": 9}
    assert problem(world.operator.post("/templates/disable", missing)) == "not-found"


def test_catalog_shows_what_an_agent_needs(world: World, atlas: Trader, nova: Trader) -> None:
    order = next(t for t in atlas.get("/templates") if t["name"] == "purchase-order")
    assert order["roles"] == ["buyer", "seller"]
    assert order["terms"]["properties"].keys() == {"item", "quantity", "unit_price"}
    assert {agent["id"] for agent in atlas.get("/agents")} == {atlas.id, nova.id}
    assert atlas.get("/exchange")["key"] == world.exchange.key.public.model_dump()


def test_open_deals_are_limited_per_agent(world: World, atlas: Trader, nova: Trader) -> None:
    object.__setattr__(world.exchange, "open_deals_per_agent", 2)
    first = atlas.order(nova)
    atlas.order(nova)
    others = {"seller": nova.id}
    assert problem(atlas.draft("purchase-order", ORDER, others=others)) == "too-many-open"
    ok(nova.draft("listing", {"item": "sensor"}))
    ok(atlas.post(f"/transactions/{first['id']}/discard", {}))
    atlas.order(nova)


def test_the_log_says_who_changed_what_but_nothing_readable(
    world: World, atlas: Trader, nova: Trader
) -> None:
    deal = world.accepted(atlas, nova)
    ok(atlas.commit(deal))
    world.clock.advance(timedelta(days=1))
    entries = world.exchange.database.run(lambda connection: list(log.read(connection, 10**6)))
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
        entry.body["state"] for entry in entries if entry.body.get("transaction") == deal["id"]
    ]
    assert states == ["proposed", "accepted", "committing"]


def test_replacing_a_lost_key_cancels_what_the_old_one_signed(
    world: World, atlas: Trader, nova: Trader
) -> None:
    deal = world.accepted(atlas, nova)
    new, path = PrivateKey.generate(), f"/agents/{nova.id}/key"
    wrong = _replacement(nova, new, approve=False) | {
        "proof": claim_key(nova.key, EXCHANGE, nova.login, new.public)
    }
    assert problem(nova.owner.send("PUT", path, wrong)) == "invalid"
    assert atlas.state(deal) == "accepted"
    body = _replacement(nova, new, approve=False)
    ok(nova.owner.send("PUT", path, body))
    assert atlas.get(f"/transactions/{deal['id']}")["reason"] == "key-revoked"
    ok(nova.owner.send("PUT", path, body))


def test_a_server_that_stops_while_revoking_leaves_nothing_valid(
    world: World, atlas: Trader, nova: Trader, monkeypatch: pytest.MonkeyPatch
) -> None:
    late, waiting = world.accepted(atlas, nova), world.accepted(atlas, nova, quantity="1")
    with monkeypatch.context() as patch:
        patch.setattr(agreements, "cancel_each", _stop)
        answer = nova.owner.send("DELETE", f"/agents/{nova.id}/mandate")
        assert answer.status_code == 500
    assert ok(atlas.commit(late)).json()["state"] == "cancelled"
    nova.owner.give_mandate(nova)
    assert ok(atlas.send("GET", f"/transactions/{waiting['id']}")).json()["state"] == "cancelled"


def _stop(*_: object) -> int:
    raise RuntimeError("the server stopped")


def test_adding_a_principal_again_returns_the_same_one(world: World) -> None:
    assert world.principal("bob").id == world.principal("bob").id
