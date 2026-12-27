"""A backup is restored, and what it lost is put back.

It comes from the parties' receipts.
"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import timedelta
import json
from pathlib import Path
import threading
import time
from typing import Any

import pytest
from sqlalchemy import event

from barter.core.calls import Answer, Service
from barter.core.deal import MOST_CALLS
from barter.protocol import canonical, handovers
from barter.protocol.api import TransactionInfo
from barter.protocol.ids import TemplateName, TransactionId
from barter.protocol.keys import PrivateKey, Token
from barter.server.errors import ProblemError
from barter.server.operations import catalog, erasure, people, recovery
from barter.server.storage import log, recovery_list
from barter.server.storage.recovery_list import RecoveryList
from barter.server.worker import recovery as services
from barter.server.worker.adapters import OutsideCall
from tests.server import helpers
from tests.server.helpers import FULFILMENT, PAYMENTS, Trader, World
from tests.server.restore import Backup
from tests.server.test_worker import NO_REPEATS, Shop


@dataclass
class Disaster(Shop):
    """A shop whose database can be lost."""

    owner_url: str = ""
    folder: Path = Path()

    @property
    def list(self) -> RecoveryList:
        return RecoveryList(self.folder)

    def back_up(self) -> Backup:
        return Backup.take(self.world.exchange.database, self.owner_url)

    def write_list(self) -> None:
        self.list.catch_up(self.world.exchange.database)

    def start(self) -> int:
        return recovery.start(self.world.exchange, self.list)

    def go_on(
        self, *, last: bool = False, without_units: bool = False
    ) -> services.Report:
        adapters = {PAYMENTS: self.payments, FULFILMENT: self.fulfilment}
        return services.go_on(
            self.world.exchange,
            adapters,
            last=last,
            without_units=without_units,
        )

    def open_despite_problems(self) -> services.Report:
        report = self.go_on(last=True, without_units=True)
        services.finish(self.world.exchange, report)
        return report

    def charge(self, deal: Any) -> None:
        """Commit, and stop right after the first service was called."""
        helpers.ok(self.atlas.commit(deal))
        worker, before = self.worker(threads=1), len(self.payments.happened)
        while len(self.payments.happened) == before:
            assert worker.work_once()

    def hand_in(self, trader: Trader, deal: Any) -> Any:
        return trader.post("/transactions/handed-in", {"unfinished": deal})

    def open_again(self) -> None:
        report = self.go_on(last=True)
        assert report.is_done, str(report)
        services.finish(self.world.exchange, report)

    def receipt(self, deal: Any) -> dict[str, Any]:
        return {
            "receipt": self.atlas.get(f"/transactions/{deal['id']}/receipt")
        }


@pytest.fixture
def shop(
    world: World, atlas: Trader, nova: Trader, owner_url: str, tmp_path: Path
) -> Disaster:
    return Disaster(world, atlas, nova, owner_url=owner_url, folder=tmp_path)


def _finished(shop: Disaster, quantity: str) -> Any:
    deal = shop.commit(quantity)
    shop.finish()
    return deal


def test_lost_deals_come_back_from_receipts(shop: Disaster) -> None:
    atlas, nova = shop.atlas, shop.nova
    kept = _finished(shop, "1")
    accepted = shop.world.accepted(atlas, nova, quantity="2")
    committing = shop.commit("3")
    backup = shop.back_up()

    lost = _finished(shop, "4")
    helpers.ok(atlas.commit(accepted))
    shop.finish()
    assert atlas.state(committing) == "committed"
    link = {"kind": "reverses", "transaction": lost["id"]}
    terms = {"quantity": "4", "amount": "108"}
    refund = helpers.ok(
        nova.draft("refund", terms, others={"buyer": atlas.id}, link=link)
    ).json()
    helpers.ok(nova.propose(refund))
    helpers.ok(atlas.accept(refund))
    helpers.ok(nova.commit(refund))
    shop.finish()
    everything = (lost, accepted, committing, refund)
    receipts = {deal["id"]: shop.receipt(deal) for deal in everything}
    balances = [(t.get("/balances")) for t in (atlas, nova)]
    calls = len(shop.payments.happened), len(shop.fulfilment.happened)

    backup.restore()
    assert atlas.send("GET", f"/transactions/{lost['id']}").status_code == 404
    refused = atlas.commit(accepted)
    assert (refused.status_code, refused.json()["problem"]) == (503, "closed")
    assert atlas.get("/exchange")["recovering_from"] is None
    shop.start()
    assert atlas.get("/exchange")["recovering_from"] is not None
    assert atlas.commit(accepted).json()["problem"] == "closed"
    for number, receipt in enumerate(receipts.values()):
        for trader in (atlas, nova)[number % 2 :]:
            helpers.ok(trader.post("/transactions/handed-in", receipt))
    shop.open_again()

    assert [t.get("/balances") for t in (atlas, nova)] == balances
    for deal in (*everything, kept):
        assert atlas.state(deal) == "committed"
    for deal in everything:
        assert shop.receipt(deal) == receipts[deal["id"]]
    shop.finish()
    assert (len(shop.payments.happened), len(shop.fulfilment.happened)) == calls
    # The payment's reference was found again, and the limits of a refund still
    # hold.
    reference = shop.payments.happened[-1].request["payment"]
    assert (
        atlas.get(f"/transactions/{refund['id']}")["content"]["preview"][
            "calls"
        ][0]["request"]["payment"]
        == reference
    )
    again = helpers.ok(
        nova.draft(
            "refund",
            {"quantity": "1", "amount": "27"},
            others={"buyer": atlas.id},
            link={"kind": "reverses", "transaction": accepted["id"]},
        )
    )
    helpers.ok(nova.propose(again.json()))
    shop.world.exchange.database.run(log.verify)


def test_a_commit_that_was_lost_halfway_is_found_at_the_services(
    shop: Disaster,
) -> None:
    accepted = shop.world.accepted(shop.atlas, shop.nova)
    unknown_to_backup = shop.back_up()
    offered = shop.world.accepted(shop.atlas, shop.nova, quantity="2")
    kept = shop.atlas.get(f"/transactions/{offered['id']}")
    for deal in (accepted, offered):
        helpers.ok(shop.atlas.commit(deal))
    worker = shop.worker(threads=1)
    while len(shop.payments.happened) < 2:
        assert worker.work_once()

    unknown_to_backup.restore()
    shop.start()
    helpers.ok(shop.atlas.post("/transactions/handed-in", {"unfinished": kept}))
    report = shop.go_on()
    assert {each.transaction for each in report.findings} == {
        accepted["id"],
        offered["id"],
    }
    assert "payments_1" in str(report)
    helpers.ok(shop.atlas.owner.issue("x", "1"))  # Owners can already act.
    services.finish(shop.world.exchange, report)
    # It can never be charged under the same key again.
    assert shop.atlas.state(accepted) == "cancelled"


def test_a_started_commit_goes_on_where_the_services_are(
    shop: Disaster,
) -> None:
    deal = shop.commit()
    backup = shop.back_up()
    shop.finish()
    backup.restore()
    shop.start()
    shop.open_again()
    shop.finish()
    assert shop.atlas.state(deal) == "committed"
    assert shop.happened(deal) == {"charge": 1, "ship": 1}


def test_a_service_that_cannot_say_makes_the_deal_stuck(shop: Disaster) -> None:
    shop.payments.abilities = Service(
        can_look_up=False,
        recognises_repeats=False,
        longest_call=timedelta(seconds=5),
    )
    deal = shop.commit()
    backup = shop.back_up()
    shop.finish()
    backup.restore()
    shop.start()
    shop.open_again()
    assert shop.atlas.state(deal) == "stuck"
    assert shop.happened(deal)["charge"] == 1


def test_revocations_and_erasures_are_repeated(shop: Disaster) -> None:
    world, atlas, nova = shop.world, shop.atlas, shop.nova
    eve = world.buyer("eve")
    old = _finished(shop, "1")
    offer = world.accepted(eve, nova)
    listing = atlas.order(nova)
    helpers.ok(atlas.propose(listing))
    backup = shop.back_up()

    helpers.ok(eve.owner.revoke(eve, "key"))
    helpers.ok(atlas.owner.revoke(atlas, "mandate"))
    erasure.erase(world.exchange, TransactionId(old["id"]), early=True)
    catalog.disable(world.exchange, TemplateName("listing"), 1)
    shop.write_list()

    backup.restore()
    assert shop.start() == 4
    assert eve.commit(offer).is_error
    shop.open_again()
    assert nova.state(offer) == "cancelled"
    assert atlas.state(listing) == "cancelled"
    assert (
        helpers.problem(atlas.send("GET", f"/transactions/{old['id']}"))
        == "erased"
    )
    assert "listing" not in {each["name"] for each in atlas.get("/templates")}
    assert helpers.problem(atlas.send("GET", "/me/mandate")) == "not-found"
    # The owner gives a new mandate, and a second recovery does not take it away
    # again.
    atlas.owner.give_mandate(atlas)
    helpers.ok(atlas.propose(atlas.order(nova)))
    world.clock.advance(timedelta(seconds=1))
    shop.write_list()
    assert shop.start() == 0
    shop.open_again()
    helpers.ok(atlas.send("GET", "/me/mandate"))


def test_an_erased_deal_never_comes_back(shop: Disaster) -> None:
    backup = shop.back_up()
    deal = _finished(shop, "5")
    receipt = shop.receipt(deal)
    balances = shop.atlas.get("/balances")
    erasure.erase(shop.world.exchange, TransactionId(deal["id"]), early=True)
    shop.write_list()
    backup.restore()
    shop.start()
    helpers.ok(shop.atlas.post("/transactions/handed-in", receipt))
    shop.open_again()
    assert shop.atlas.get("/balances") == balances
    assert (
        helpers.problem(shop.atlas.send("GET", f"/transactions/{deal['id']}"))
        == "erased"
    )


def test_a_deal_erased_after_the_backup_waits_for_its_receipt(
    shop: Disaster,
) -> None:
    deal = shop.commit("5")
    backup = shop.back_up()
    shop.finish()
    receipt = shop.receipt(deal)
    erasure.erase(shop.world.exchange, TransactionId(deal["id"]), early=True)
    shop.write_list()
    backup.restore()
    shop.start()
    assert "nobody has handed in" in str(shop.go_on())
    helpers.ok(shop.nova.post("/transactions/handed-in", receipt))
    shop.open_again()
    assert (
        helpers.problem(shop.atlas.send("GET", f"/transactions/{deal['id']}"))
        == "erased"
    )
    assert shop.nova.balance("sensor") == ("95", "0")


def test_only_genuine_receipts_from_parties_are_taken(shop: Disaster) -> None:
    deal = _finished(shop, "1")
    receipt = shop.receipt(deal)
    eve = shop.world.trader("eve")
    assert (
        helpers.problem(shop.atlas.post("/transactions/handed-in", receipt))
        == "not-recovering"
    )
    shop.start()
    assert (
        helpers.problem(eve.post("/transactions/handed-in", receipt))
        == "not-found"
    )
    changed = {
        "receipt": (
            receipt["receipt"]
            | {"key": PrivateKey.generate().public.model_dump()}
        )
    }
    assert (
        helpers.problem(shop.atlas.post("/transactions/handed-in", changed))
        == "invalid"
    )
    terms = receipt["receipt"]["content"] | {"terms": {}}
    other = {"receipt": receipt["receipt"] | {"content": terms}}
    assert (
        helpers.problem(shop.atlas.post("/transactions/handed-in", other))
        == "invalid"
    )
    assert (
        helpers.problem(shop.atlas.post("/transactions/handed-in", {}))
        == "invalid"
    )


def test_missing_units_are_reported_and_can_be_issued(shop: Disaster) -> None:
    backup = shop.back_up()
    helpers.ok(shop.nova.owner.issue("sensor", "50", request="more"))
    lots = shop.world.accepted(
        shop.atlas, shop.nova, quantity="120", unit_price=_cheap()
    )
    helpers.ok(shop.atlas.commit(lots))
    shop.finish()
    receipt = shop.receipt(lots)
    backup.restore()
    shop.start()
    helpers.ok(shop.atlas.post("/transactions/handed-in", receipt))
    report = shop.go_on()
    assert [each[0] for each in report.problems] == [lots["id"]]
    with pytest.raises(ProblemError, match="not entered"):
        recovery.finish(shop.world.exchange)
    helpers.ok(shop.nova.owner.issue("sensor", "50", request="more"))
    shop.open_again()
    assert shop.nova.balance("sensor") == ("30", "0")


def _cheap() -> dict[str, str]:
    return {"amount": "1", "currency": "EUR"}


def test_the_receipt_key_can_be_replaced(shop: Disaster) -> None:
    exchange = shop.world.exchange
    first, second, third = (
        exchange.key,
        PrivateKey.generate(),
        PrivateKey.generate(),
    )
    recovery.replace_receipt_key(exchange, second.public)
    object.__setattr__(exchange, "key", second)
    recovery.replace_receipt_key(exchange, third.public)
    object.__setattr__(exchange, "key", third)
    info = shop.atlas.get("/exchange")
    tokens = [Token(each) for each in info["handovers"]]
    assert handovers.later_keys(exchange.id, first.public, tokens) == (
        second.public,
        third.public,
    )
    assert (
        handovers.later_keys(exchange.id, PrivateKey.generate().public, tokens)
        == ()
    )


def test_nothing_changes_before_someone_has_looked(shop: Disaster) -> None:
    backup = shop.back_up()
    backup.restore()
    changes: list[Callable[[], Any]] = [
        lambda: shop.atlas.order(shop.nova),
        lambda: helpers.ok(shop.atlas.owner.issue("x", "1")),
        lambda: helpers.ok(shop.atlas.owner.revoke(shop.atlas, "key")),
        lambda: catalog.disable(
            shop.world.exchange, TemplateName("listing"), 1
        ),
        shop.write_list,
        shop.go_on,
    ]
    for change in changes:
        with pytest.raises((ProblemError, AssertionError)):
            change()
    assert not shop.worker().work_once()
    shop.start()
    shop.open_again()
    shop.atlas.order(shop.nova)


def test_two_operators_at_once_do_not_skip_a_step(shop: Disaster) -> None:
    deal = shop.commit()
    backup = shop.back_up()
    worker = shop.worker(threads=1)
    while not shop.payments.happened:
        assert worker.work_once()
    backup.restore()
    shop.start()
    both, look_up = threading.Barrier(2), shop.payments.look_up

    def together(call: OutsideCall) -> Answer:
        answer = look_up(call)
        both.wait(10)
        return answer

    shop.payments.look_up = together  # type: ignore[method-assign]
    with ThreadPoolExecutor(2) as pool:
        for each in [pool.submit(shop.go_on, last=True) for _ in range(2)]:
            each.result()
    shop.payments.look_up = look_up  # type: ignore[method-assign]
    services.finish(shop.world.exchange, shop.go_on(last=True))
    shop.finish()
    assert shop.atlas.state(deal) == "committed"
    assert shop.happened(deal) == {"charge": 1, "ship": 1}


@pytest.mark.parametrize("state", ["draft", "proposed", "accepted"])
@pytest.mark.parametrize("can_look_up", [True, False])
def test_a_lost_commit_never_happens_twice(
    shop: Disaster, state: str, can_look_up: bool
) -> None:
    shop.payments.abilities = replace(NO_REPEATS, can_look_up=can_look_up)
    deal = shop.atlas.order(shop.nova)
    steps = [
        lambda: helpers.ok(shop.atlas.propose(deal)),
        lambda: helpers.ok(shop.nova.accept(deal)),
    ]
    known = ["draft", "proposed", "accepted"].index(state)
    for step in steps[:known]:
        step()
    backup = shop.back_up()
    for step in steps[known:]:
        step()
    shop.charge(deal)
    backup.restore()
    shop.start()
    report = shop.open_despite_problems()
    assert deal["id"] in {each.transaction for each in report.findings}
    assert shop.atlas.state(deal) == "cancelled"
    assert len(shop.payments.happened) == 1


def test_a_receipt_wins_even_if_its_units_are_lost(shop: Disaster) -> None:
    lots = shop.world.accepted(
        shop.atlas, shop.nova, quantity="80", unit_price=_cheap()
    )
    helpers.ok(
        shop.nova.owner.issue("sensor", "50", request="less", change="remove")
    )
    backup = shop.back_up()
    helpers.ok(shop.nova.owner.issue("sensor", "50", request="more"))
    helpers.ok(shop.atlas.commit(lots))
    shop.finish()
    receipt = shop.receipt(lots)
    backup.restore()
    shop.start()
    helpers.ok(shop.atlas.post("/transactions/handed-in", receipt))
    report = shop.go_on(last=True)
    assert report.problems == ((lots["id"], "there are not enough units"),)
    assert (
        not report.findings
    )  # Nobody is told to undo a deal that has a receipt.
    with pytest.raises(ProblemError, match="receipt has to be entered"):
        services.finish(shop.world.exchange, report)
    assert shop.open_despite_problems().without_units == (lots["id"],)
    assert shop.atlas.state(lots) == "committed"
    assert shop.receipt(lots) == receipt
    assert shop.nova.balance("sensor") == ("50", "0")
    shop.world.exchange.database.run(log.verify)


def test_nothing_that_arrives_during_the_finish_is_lost(shop: Disaster) -> None:
    backup = shop.back_up()
    deal = _finished(shop, "2")
    offered = shop.world.accepted(shop.atlas, shop.nova)
    receipt, kept = (
        shop.receipt(deal),
        shop.atlas.get(f"/transactions/{offered['id']}"),
    )
    backup.restore()
    shop.start()
    report = shop.go_on(last=True)
    helpers.ok(shop.atlas.post("/transactions/handed-in", receipt))
    with pytest.raises(ProblemError, match="not entered yet"):
        services.finish(shop.world.exchange, report)
    # Even if it arrives so late in the last look that only the report still
    # sees it.
    late = replace(report, problems=((deal["id"], recovery.NOT_TRIED),))
    with pytest.raises(ProblemError, match="not entered yet"):
        services.finish(shop.world.exchange, late)
    report = shop.go_on(last=True)
    helpers.ok(shop.hand_in(shop.atlas, kept))
    with pytest.raises(ProblemError, match="not entered yet"):
        services.finish(shop.world.exchange, report)
    shop.open_again()
    assert shop.atlas.state(deal) == "committed"


def _forge(kept: Any, calls: list[Any]) -> Any:
    """The same deal, but it would call something else."""
    info = TransactionInfo.model_validate_json(canonical.canonical_json(kept))
    content = info.content.model_copy(
        update={"preview": info.content.preview | {"calls": calls}}
    )
    envelope = info.envelope.model_copy(update={"content": content.hash()})
    changed = info.model_copy(
        update={"content": content, "envelope": envelope, "signatures": ()}
    )
    return json.loads(changed.model_dump_json())


def test_a_false_copy_of_a_deal_hides_nothing(shop: Disaster) -> None:
    backup = shop.back_up()
    deal = shop.world.accepted(shop.atlas, shop.nova)
    kept = shop.atlas.get(f"/transactions/{deal['id']}")
    [call, *_] = kept["content"]["preview"]["calls"]
    shop.charge(deal)
    backup.restore()
    shop.start()
    helpers.ok(shop.hand_in(shop.nova, _forge(kept, [])))
    helpers.ok(shop.hand_in(shop.atlas, kept))
    [finding] = shop.go_on().findings
    assert finding.transaction == deal["id"]
    assert shop.atlas.id in finding.text
    # Nobody can make the exchange ask for ages, or ask a service that does not
    # exist.
    many = _forge(kept, [call] * (MOST_CALLS + 1))
    assert helpers.problem(shop.hand_in(shop.nova, many)) == "invalid"
    elsewhere = _forge(kept, [call | {"service": "nowhere"}])
    assert helpers.problem(shop.hand_in(shop.nova, elsewhere)) == "invalid"


def test_a_receipt_key_that_was_never_used_does_no_harm(shop: Disaster) -> None:
    exchange = shop.world.exchange
    first, unused, second = (
        exchange.key,
        PrivateKey.generate(),
        PrivateKey.generate(),
    )
    recovery.replace_receipt_key(exchange, unused.public)
    recovery.replace_receipt_key(exchange, second.public)
    object.__setattr__(exchange, "key", second)
    tokens = [Token(each) for each in shop.atlas.get("/exchange")["handovers"]]
    assert second.public in handovers.later_keys(
        exchange.id, first.public, tokens
    )
    assert handovers.earlier_keys(exchange.id, second.public, tokens) == (
        first.public,
    )


def test_the_list_survives_slow_storage(
    shop: Disaster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database ends a transaction that waits.

    So nothing may be open during a write.
    """
    limit = "SET SESSION idle_in_transaction_session_timeout = '300ms'"
    write, database = (
        RecoveryList._write,  # pyright: ignore[reportPrivateUsage]
        shop.world.exchange.database,
    )

    @event.listens_for(database.engine, "checkout")
    def shorter(connection: Any, *_: object) -> None:  # pyright: ignore[reportUnusedFunction]
        connection.execute(limit)
        connection.commit()

    def slow(self: RecoveryList, name: str, content: bytes) -> None:
        time.sleep(0.05)
        write(self, name, content)

    monkeypatch.setattr(RecoveryList, "_write", slow)
    monkeypatch.setattr(recovery_list, "_AT_ONCE", 10)
    for _ in range(12):
        helpers.ok(shop.atlas.owner.revoke(shop.atlas, "mandate"))
        shop.atlas.owner.give_mandate(shop.atlas)
    shop.write_list()
    assert len(list(shop.list.entries())) >= 24
    newest = database.run(log.newest)
    checked = shop.list.checked()
    assert newest is not None
    assert checked is not None
    assert checked.hash == newest.hash()


def test_a_restored_owner_gets_a_login(shop: Disaster) -> None:
    backup = shop.back_up()
    late = shop.world.trader("late")
    deal = shop.world.accepted(late, shop.nova, quantity="1")
    helpers.ok(late.commit(deal))
    shop.finish()
    receipt = {"receipt": late.get(f"/transactions/{deal['id']}/receipt")}
    backup.restore()
    shop.start()
    helpers.ok(shop.nova.post("/transactions/handed-in", receipt))
    shop.open_again()

    exchange, owner = shop.world.exchange, late.owner.id
    assert people.who_is(exchange, "late-owner-again") is None
    people.add_principal(exchange, "late-owner-again", restored=owner)
    assert people.who_is(exchange, "late-owner-again") == owner
    with pytest.raises(ProblemError, match="has a login"):
        people.add_principal(exchange, "another", restored=owner)
