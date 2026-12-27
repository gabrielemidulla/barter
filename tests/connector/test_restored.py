"""The exchange is restored from a backup, or changes its receipt key.

The connectors cope.
"""

from datetime import timedelta
from pathlib import Path

import pytest

from tests.connector import helpers
from tests.connector.helpers import Machine
from tests.connector.test_trading import ORDER
from tests.server.helpers import FULFILMENT, PAYMENTS, World
from tests.server.restore import Backup
from transactor.connector.agent import Agent
from transactor.connector.client import Client
from transactor.connector.errors import DishonestError, ExchangeError
from transactor.protocol.api import HandIn, RequestId
from transactor.protocol.ids import RoleName, TemplateName, TransactionId
from transactor.protocol.keys import PrivateKey
from transactor.server.operations import recovery
from transactor.server.storage.recovery_list import RecoveryList
from transactor.server.worker import recovery as services
from transactor.server.worker.loop import Worker
from transactor.simulation.fake_services import FakeService


def _trade(
    buyer: Agent, seller: Machine, worker: Worker, request: str
) -> TransactionId:
    offer = buyer.create(
        RequestId(request),
        TemplateName("purchase-order"),
        ORDER | {"quantity": "1"},
        {RoleName("seller"): seller.id},
    )
    deal = offer.transaction
    buyer.propose(deal, offer.hash)
    other = seller.open()
    other.accept(deal, other.look(deal).hash)
    buyer.commit(deal, offer.hash, wait_seconds=0)
    while worker.work_once():
        pass
    return deal


def test_agents_hand_in_what_the_backup_lost(
    world: World, owner_url: str, tmp_path: Path
) -> None:
    fakes = {name: FakeService(name) for name in (PAYMENTS, FULFILMENT)}
    worker = Worker(world.exchange, fakes)
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    agent = buyer.open()
    backup = Backup.take(world.exchange.database, owner_url)
    collected = _trade(agent, seller, worker, "r1")
    agent.receipt(collected)
    unknown = _trade(
        agent, seller, worker, "r2"
    )  # Nobody has fetched this receipt.
    assert agent.hand_in() == 0

    backup.restore()
    recovery.start(world.exchange, RecoveryList(tmp_path))
    assert agent.hand_in() == 2
    assert agent.hand_in() == 0
    report = services.go_on(world.exchange, fakes, last=True)
    assert report.entered == 1
    assert {finding.transaction for finding in report.findings} == {unknown}
    services.finish(world.exchange, report)
    assert agent.look(collected).state == "committed"
    agent.collect_receipts()


def test_agents_follow_a_new_receipt_key(world: World, tmp_path: Path) -> None:
    worker = Worker(
        world.exchange, {n: FakeService(n) for n in (PAYMENTS, FULFILMENT)}
    )
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    agent = buyer.open()
    before = _trade(agent, seller, worker, "r1")
    new = PrivateKey.generate()
    recovery.replace_receipt_key(world.exchange, new.public)
    object.__setattr__(world.exchange, "key", new)
    after = _trade(agent, seller, worker, "r2")
    for deal in (before, after):
        agent.receipt(deal)
    known = buyer.home.known()
    assert known is not None
    assert known.later_keys == (new.public,)

    object.__setattr__(world.exchange, "key", PrivateKey.generate())
    stolen = _trade(agent, seller, worker, "r3")
    with pytest.raises(DishonestError):
        agent.receipt(stolen)


def test_agents_hand_in_again_after_a_busy_moment_or_another_restore(
    world: World,
    owner_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = Worker(
        world.exchange, {n: FakeService(n) for n in (PAYMENTS, FULFILMENT)}
    )
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    agent = buyer.open()
    backup = Backup.take(world.exchange.database, owner_url)
    agent.receipt(_trade(agent, seller, worker, "r1"))
    backup.restore()
    recovery.start(world.exchange, RecoveryList(tmp_path))

    def busy(_: Client, item: HandIn) -> None:
        raise ExchangeError("busy", f"Not now: {item.receipt is not None}")

    with monkeypatch.context() as patch:
        patch.setattr(Client, "hand_in", busy)
        assert agent.hand_in() == 0
    assert agent.hand_in() == 1
    world.clock.advance(timedelta(seconds=1))
    # So soon that no agent saw the exchange closed in between.
    backup.restore()
    recovery.start(world.exchange, RecoveryList(tmp_path))
    assert agent.hand_in() == 1
