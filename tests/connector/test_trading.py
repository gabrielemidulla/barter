"""Two agents trade through MCP, each with its own connector."""

from collections.abc import Generator
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import threading
from typing import Any

import anyio
from mcp import Client as McpClient
from mcp import StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

from tests.connector import helpers
from tests.connector.helpers import ORDER, Machine, Model
from tests.server import helpers as server_helpers
from tests.server.helpers import FULFILMENT, PAYMENTS, World
from transactor.server.worker.loop import Worker
from transactor.simulation.fake_services import FakeService, Fault

TOOLS = {
    "list_templates",
    "get_template",
    "list_agents",
    "list_balances",
    "list_transactions",
    "create_transaction",
    "preview_transaction",
    "propose_transaction",
    "accept_transaction",
    "reject_transaction",
    "commit_transaction",
    "rollback_transaction",
    "get_receipt",
    "get_news",
    "send_message",
    "list_messages",
    "save_files",
}
FAILED = 'failed. The service says: "refused, as a test asked for"'


@contextmanager
def working(world: World, *shipping: Fault) -> Generator[None]:
    services = {name: FakeService(name) for name in (PAYMENTS, FULFILMENT)}
    services[FULFILMENT].faults.extend(shipping)
    stop = threading.Event()
    thread = threading.Thread(
        target=Worker(world.exchange, services).run, args=(stop,)
    )
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def process(machine: Machine) -> McpClient:
    """Starts `transactor connect` the way a real MCP client does."""
    return McpClient(
        stdio_client(
            StdioServerParameters(
                command=sys.executable,
                args=["-c", "from transactor.cli import app; app()", "connect"],
                env={"TRANSACTOR_HOME": str(machine.home.folder)},
            )
        )
    )


def test_two_agents_in_their_own_processes_complete_a_purchase_order(
    world: World, tmp_path: Path
) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)

    async def trade() -> None:
        async with process(buyer) as one, process(seller) as two:
            atlas, nova = Model(one), Model(two)
            assert {
                tool.name for tool in (await one.list_tools()).tools
            } == TOOLS

            kinds = (await atlas.call("list_templates"))["templates"]
            assert "purchase-order" in {kind["template"] for kind in kinds}
            assert all(
                kind.keys() == {"template", "version", "about"}
                for kind in kinds
            )
            order = await atlas.call("get_template", template="purchase-order")
            assert set(order["terms"]["properties"]) == set(ORDER)
            assert (order["whoever_creates_it_is"], order["others"]) == (
                "buyer",
                ["seller"],
            )
            assert "list_templates" in await atlas.fail(
                "get_template", template="gift"
            )
            assert "list_templates" in await atlas.fail(
                "get_template", template="purchase-order", version=999
            )
            found = (await atlas.call("list_agents"))["agents"]
            [other] = [each["agent"] for each in found if not each["is_you"]]
            deal = await atlas.call(
                "create_transaction",
                request_id="order-1",
                template="purchase-order",
                terms=ORDER,
                others={"seller": other},
            )
            assert deal["counts_against_limits"]["buyer"] == ["1350 EUR"]
            assert deal["cannot_be_undone"] == ["fulfilment ship"]
            await atlas.step("propose_transaction", deal)

            [offer] = (
                await nova.call("list_transactions", states=["proposed"])
            )["deals"]
            assert offer["terms_written_by_parties"] == ORDER
            assert offer["others"] == {"buyer": buyer.id}
            seen = await nova.call(
                "preview_transaction", transaction=offer["transaction"]
            )
            assert seen["written_by_parties"]["terms"] == ORDER
            assert (await nova.step("accept_transaction", seen))[
                "state"
            ] == "accepted"

            done = await atlas.step("commit_transaction", deal)
            assert done["state"] == "committed"
            assert done["commit_before"] is None
            assert [step.split(",")[0] for step in done["steps"]] == [
                "payments charge: done",
                "fulfilment ship: done",
            ]
            for side in (atlas, nova):
                receipt = await side.call(
                    "get_receipt", transaction=deal["transaction"]
                )
                assert "signed_text" not in receipt
                assert receipt["outcome"] == "committed"
                assert Path(receipt["saved_as"]).exists()

    with working(world):
        anyio.run(trade)
    assert helpers.balance(world, buyer.owner.id, "budget-eur") == "3650"
    assert helpers.balance(world, seller.owner.id, "sensor") == "50"


async def _offer(
    atlas: Model, seller: Machine, request: str = "r1", **changes: Any
) -> Any:
    deal = await atlas.call(
        "create_transaction",
        request_id=request,
        template="purchase-order",
        terms=ORDER | changes,
        others={"seller": seller.id},
    )
    return deal | await atlas.step("propose_transaction", deal)


def test_other_terms_are_suggested_and_replace_the_offer(
    world: World, tmp_path: Path
) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)

    async def trade() -> None:
        async with helpers.model(buyer) as one, helpers.model(seller) as two:
            atlas, nova = Model(one), Model(two)
            deal = await _offer(atlas, seller)
            better = ORDER | {"unit_price": {"amount": "28", "currency": "EUR"}}
            await nova.answer(
                "reject_transaction", deal, suggested_terms=better
            )
            # Repeating a call returns what happened, even though it has a new
            # random value.
            again = await nova.answer(
                "reject_transaction", deal, suggested_terms=better
            )
            assert again["state"] == "cancelled"

            seen = await atlas.call(
                "preview_transaction", transaction=deal["transaction"]
            )
            assert seen["written_by_parties"]["suggested_terms"] == better
            assert "replaces" in seen["next_steps"][0]
            new = await atlas.call(
                "create_transaction",
                request_id="r2",
                template="purchase-order",
                terms=better,
                others={"seller": seller.id},
                link={"kind": "replaces", "transaction": deal["transaction"]},
            )
            assert new["linked_to"] == f"replaces {deal['transaction']}"
            await atlas.step("propose_transaction", new)
            assert (await nova.answer("accept_transaction", new))[
                "state"
            ] == "accepted"

    anyio.run(trade)


def test_the_owner_approves_through_the_link_the_agent_shows(
    world: World, tmp_path: Path
) -> None:
    limit = {
        "currency": "EUR",
        "per_deal": "1500",
        "per_period": "3000",
        "approval_above": "100",
    }
    buyer, seller = helpers.buyer_and_seller(world, tmp_path, limits=[limit])

    async def trade() -> None:
        async with helpers.model(buyer) as one:
            atlas = Model(one)
            may = (await atlas.call("list_balances"))["you_may"]
            assert may["limits"] == [
                limit | {"used_this_period": "0", "left_this_period": "3000"}
            ]
            assert "purchase-order" in may["kinds_of_deal"]
            waiting = await _offer(atlas, seller)
            assert waiting["state"] == "draft"
            change = helpers.change_in(waiting["waiting_for_your_owner"])
            await anyio.to_thread.run_sync(
                lambda: server_helpers.ok(buyer.owner.confirm(change))
            )
            seen = await atlas.call(
                "preview_transaction", transaction=waiting["transaction"]
            )
            assert seen["waiting_for_your_owner"] is None
            assert seen["next_steps"] == [
                "your owner has approved this deal: propose_transaction to"
                " sign it"
            ]
            assert (await atlas.step("propose_transaction", waiting))[
                "state"
            ] == "proposed"
            [after] = (await atlas.call("list_balances"))["you_may"]["limits"]
            assert (after["used_this_period"], after["left_this_period"]) == (
                "1350",
                "1650",
            )

    anyio.run(trade)


def test_backing_out_and_refunding(world: World, tmp_path: Path) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)

    async def trade() -> None:
        async with helpers.model(buyer) as one, helpers.model(seller) as two:
            atlas, nova = Model(one), Model(two)
            draft = await atlas.call(
                "create_transaction",
                request_id="draft",
                template="purchase-order",
                terms=ORDER,
                others={"seller": seller.id},
            )
            for _ in range(2):
                assert (await atlas.step("rollback_transaction", draft))[
                    "state"
                ] == "cancelled"

            deal = await _offer(atlas, seller, "withdrawn")
            await nova.answer("accept_transaction", deal)
            assert (await nova.step("rollback_transaction", deal))[
                "state"
            ] == "cancelled"
            assert "no longer in a state" in await atlas.fail(
                "commit_transaction",
                transaction=deal["transaction"],
                hash=deal["hash"],
            )

            deal = await _offer(atlas, seller, "real")
            await nova.answer("accept_transaction", deal)
            assert (await atlas.step("commit_transaction", deal))[
                "state"
            ] == "committed"
            told = await nova.fail(
                "rollback_transaction",
                transaction=deal["transaction"],
                hash=deal["hash"],
            )
            assert "'refund'" in told
            refund = await nova.call(
                "create_transaction",
                request_id="refund",
                template="refund",
                terms={"quantity": "50", "amount": "1350"},
                others={"buyer": buyer.id},
                link={"kind": "reverses", "transaction": deal["transaction"]},
            )
            await nova.step("propose_transaction", refund)
            await atlas.answer("accept_transaction", refund)
            assert (await nova.step("commit_transaction", refund))[
                "state"
            ] == "committed"

    with working(world):
        anyio.run(trade)
    assert helpers.balance(world, buyer.owner.id, "budget-eur") == "5000"
    assert helpers.balance(world, seller.owner.id, "sensor") == "100"


def test_a_rollback_says_what_failed(world: World, tmp_path: Path) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)

    async def trade() -> None:
        async with helpers.model(buyer) as one, helpers.model(seller) as two:
            atlas, nova = Model(one), Model(two)
            deal = await _offer(atlas, seller)
            await nova.answer("accept_transaction", deal)
            done = await atlas.step("commit_transaction", deal)
            seen = await nova.call(
                "preview_transaction", transaction=deal["transaction"]
            )
            for told in (done, seen):
                assert told["state"] == "rolled-back"
                assert told["reason"].startswith(
                    f"fulfilment ship: {FAILED}. Everything before"
                )
                assert [step.split(",")[0] for step in told["steps"]] == [
                    "payments charge: done",
                    f"fulfilment ship: {FAILED}".split(",")[0],
                    "undo payments charge: done",
                ]

    with working(world, Fault.FAIL):
        anyio.run(trade)


def test_only_the_seller_can_create_a_refund(
    world: World, tmp_path: Path
) -> None:
    """A model tried it as the buyer, and then with the roles swapped."""
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)

    async def trade() -> None:
        async with helpers.model(buyer) as one, helpers.model(seller) as two:
            atlas, nova = Model(one), Model(two)
            deal = await _offer(atlas, seller)
            await nova.answer("accept_transaction", deal)
            await atlas.step("commit_transaction", deal)
            refund = {
                "request_id": "refund",
                "template": "refund",
                "terms": {"quantity": "1", "amount": "27"},
                "link": {
                    "kind": "reverses",
                    "transaction": deal["transaction"],
                },
            }
            told = await atlas.fail(
                "create_transaction", **refund, others={"seller": seller.id}
            )
            assert "Whoever creates a refund is its seller" in told
            told = await atlas.fail(
                "create_transaction", **refund, others={"buyer": seller.id}
            )
            assert "Only its agents can create this refund" in told

    with working(world):
        anyio.run(trade)


def test_mistakes_get_a_clear_answer(world: World, tmp_path: Path) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path, give=False)

    async def trade() -> None:
        async with helpers.model(buyer) as one, helpers.model(seller) as two:
            atlas, nova = Model(one), Model(two)
            order: dict[str, Any] = {
                "request_id": "a",
                "template": "purchase-order",
                "others": {"seller": seller.id},
            }
            floats = ORDER | {"quantity": 0.5}
            assert "strings" in await atlas.fail(
                "create_transaction", **order, terms=floats
            )
            assert "quantity" in await atlas.fail(
                "create_transaction", **order, terms=ORDER | {"quantity": "x"}
            )
            deal = await atlas.call("create_transaction", **order, terms=ORDER)
            other = await atlas.call(
                "create_transaction",
                **(order | {"request_id": "b"}),
                terms=ORDER,
            )
            wrong = {"transaction": deal["transaction"], "hash": other["hash"]}
            assert "Nothing was signed" in await atlas.fail(
                "propose_transaction", **wrong
            )
            right = {"transaction": deal["transaction"], "hash": deal["hash"]}
            assert "give-mandate" in await atlas.fail(
                "propose_transaction", **right
            )
            assert "nothing here" in await nova.fail(
                "preview_transaction", transaction=deal["transaction"]
            )
            assert "no receipt" in await atlas.fail(
                "get_receipt", transaction=deal["transaction"]
            )

    anyio.run(trade)
    assert buyer.wire.signatures() == 0


def test_nothing_secret_leaves_the_folder(world: World, tmp_path: Path) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    seen: list[str] = []

    async def trade() -> None:
        async with helpers.model(buyer) as one, helpers.model(seller) as two:
            atlas, nova = Model(one, seen), Model(two, seen)
            deal = await _offer(atlas, seller)
            await nova.answer("accept_transaction", deal)
            await atlas.step("rollback_transaction", deal)

    anyio.run(trade)
    everything = " ".join(seen)
    for machine in (buyer, seller):
        for request in machine.wire.sent:
            everything += f"{request.url} {request.headers} {request.content!r}"
        for file in ("signing-key.json", "login-key.json"):
            secret = json.loads((machine.home.folder / file).read_text())["d"]
            assert secret not in everything
    # Access tokens go to the exchange only, never to the model.
    assert "Bearer" not in " ".join(seen)


@pytest.mark.parametrize("ended", ["withdrawn", "committed"])
def test_receipts_arrive_even_if_the_model_never_asks(
    world: World, tmp_path: Path, ended: str
) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas, nova = buyer.open(), seller.open()

    async def offer() -> Any:
        async with helpers.model(buyer) as one:
            return await _offer(Model(one), seller)

    deal = anyio.run(offer)
    transaction = atlas.deals("mine", [], 0)[0][0].transaction
    atlas.look(transaction)
    nova.look(transaction)
    nova.accept(transaction, deal["hash"])
    assert nova.collect_receipts() == 0
    with working(world):
        if ended == "withdrawn":
            atlas.back_out(transaction, deal["hash"])
        else:
            assert (
                atlas.commit(transaction, deal["hash"], 20).state == "committed"
            )
    assert nova.collect_receipts() == 1
    assert nova.collect_receipts() == 0
    assert seller.home.receipt_file(transaction).exists()
    assert list(seller.home.open_deals()) == []
