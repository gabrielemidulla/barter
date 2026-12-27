"""The `transactor` command against a real database.

Also real worker processes that are killed.
"""

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import time
from typing import Any

import httpx2
import pytest
from sqlalchemy import make_url, text
from typer.testing import CliRunner, Result
import yaml

from tests.server import helpers
from tests.server.helpers import (
    EXCHANGE,
    FULFILMENT,
    OPERATOR_ID,
    PAYMENTS,
    Clock,
    Running,
    RunningServer,
    World,
)
from tests.server.restore import Backup
from transactor.cli import app
from transactor.server.storage.database import Database
from transactor.server.template_library import Library
from transactor.simulation import fake_services
from transactor.simulation.fake_services import FakeService, Fault
from transactor.templates.purchase_order import PurchaseOrder, Refund


@dataclass
class Setup:
    world: World
    payments: FakeService
    fulfilment: FakeService
    environment: dict[str, str]

    def change_settings(self, old: str, new: str) -> None:
        file = Path(self.environment["TRANSACTOR_SETTINGS_FILE"])
        text = file.read_text()
        assert old in text
        file.write_text(text.replace(old, new))

    def run(self, *arguments: str) -> Result:
        return CliRunner().invoke(app, list(arguments), env=self.environment)

    def start_worker(self) -> "subprocess.Popen[bytes]":
        command = [
            sys.executable,
            "-c",
            "from transactor.cli import app; app()",
            "worker",
        ]
        return subprocess.Popen(  # noqa: S603
            command,
            env=os.environ | self.environment,
            stdout=subprocess.DEVNULL,
        )

    def let_time_pass(self) -> None:
        """As if the time that a dead worker had for its job is over."""
        self.world.exchange.database.run(
            lambda connection: connection.execute(
                text("UPDATE jobs SET due_at = due_at - interval '1 hour'")
            )
        )

    def committing(self) -> int:
        query = text(
            "SELECT count(*) FROM transactions WHERE state = 'committing'"
        )
        return self.world.exchange.database.run(
            lambda connection: connection.execute(query).scalar_one()
        )


@pytest.fixture
def setup(database: Database, tmp_path: Path) -> Iterator[Setup]:
    """Everything runs on real time here.

    This is because the worker is a process of its own.
    """
    services = {
        PAYMENTS: FakeService("payments"),
        FULFILMENT: FakeService("fulfilment"),
    }
    clock = Clock(datetime.now(UTC))
    with Running(fake_services.create_app(services)) as outside:
        addresses = {name: f"{outside.url}/{name}" for name in services}
        exchange = helpers.make_exchange(database, clock)
        library = Library([PurchaseOrder(), Refund()], addresses)
        object.__setattr__(exchange, "library", library)
        helpers.set_up(exchange)
        key = tmp_path / "key.json"
        key.write_text(exchange.key.to_json())
        url = make_url(database.engine.url).render_as_string(
            hide_password=False
        )
        settings = {
            "exchange_id": str(EXCHANGE),
            "operator": str(OPERATOR_ID),
            "receipt_key_file": str(key),
            "templates": ["purchase-order", "refund"],
            "services": {
                str(name): {
                    "address": address,
                    "longest_call_seconds": 1,
                    "can_look_up": True,
                    "recognises_repeats": True,
                }
                for name, address in addresses.items()
            },
        }
        file = tmp_path / "exchange.yaml"
        file.write_text(yaml.safe_dump(settings))
        environment = {
            "TRANSACTOR_DATABASE_URL": url,
            "TRANSACTOR_SETTINGS_FILE": str(file),
        }
        with (
            RunningServer(exchange) as server,
            httpx2.Client(base_url=server.url, timeout=30) as http,
        ):
            world = World(
                exchange, clock, http, server.provider, server.login_provider
            )
            yield Setup(
                world, services[PAYMENTS], services[FULFILMENT], environment
            )


def _wait_until(done: Any, seconds: float = 60) -> None:
    deadline = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < deadline, "it took too long"
        time.sleep(0.01)


# It starts five workers, one after the other.
@pytest.mark.timeout(240)
def test_killed_processes_lose_and_repeat_nothing(setup: Setup) -> None:
    luck = random.Random(7)  # noqa: S311
    atlas, nova = setup.world.buyer(budget="50000"), setup.world.seller()
    deals = [setup.world.accepted(atlas, nova, quantity="1") for _ in range(16)]
    setup.payments.faults.extend(
        luck.choice([Fault.LOSE_ANSWER, Fault.TAKE_TIME]) for _ in deals
    )
    setup.fulfilment.faults.extend(
        [Fault.FAIL, Fault.LOSE_ANSWER, Fault.LOSE_CALL] * 2
    )
    for deal in deals:
        helpers.ok(atlas.commit(deal))

    for _ in range(4):
        before = len(setup.payments.happened)
        process = setup.start_worker()
        _wait_until(
            lambda before=before: len(setup.payments.happened) > before + 1
        )
        time.sleep(luck.random() / 20)
        process.kill()
        process.wait()
        setup.let_time_pass()
    assert setup.committing() > 0

    process = setup.start_worker()
    _wait_until(lambda: setup.committing() == 0)
    process.send_signal(signal.SIGTERM)
    assert process.wait(10) == 0

    states = Counter(atlas.state(deal) for deal in deals)
    assert states == {"committed": 14, "rolled-back": 2}
    calls = [*setup.payments.happened, *setup.fulfilment.happened]
    assert len({call.key for call in calls}) == len(calls)
    kinds = Counter(
        ("undo " if call.undo else "") + call.operation for call in calls
    )
    assert kinds == {"charge": 16, "undo charge": 2, "ship": 14}
    assert atlas.balance("budget-eur", "spent") == (str(14 * 27), "0")
    assert "are in order" in setup.run("check-log").output


def test_an_operator_solves_a_stuck_deal(setup: Setup) -> None:
    atlas, nova = setup.world.buyer(), setup.world.seller()
    deal = setup.world.accepted(atlas, nova, quantity="1")
    helpers.ok(atlas.commit(deal))
    setup.change_settings("can_look_up: true", "can_look_up: false")
    setup.payments.faults.append(Fault.LOSE_ANSWER)
    process = setup.start_worker()
    _wait_until(lambda: atlas.state(deal) == "stuck")

    assert deal["id"] in setup.run("show").output
    shown = setup.run("show", deal["id"]).output
    assert "step 1: payments charge: sent, result not known" in shown
    assert "step 2: fulfilment ship: not sent" in shown
    assert f"transactor settle {deal['id']} 1 --done or --failed" in shown

    time.sleep(1)
    unclear = setup.run("settle", deal["id"], "1", "--done")
    assert unclear.exit_code == 2
    wrong = setup.run("settle", deal["id"], "2", "--failed")
    assert (wrong.exit_code, "Not possible" in wrong.output) == (1, True)
    settled = setup.run(
        "settle", deal["id"], "1", "--done", "--reference", "pay_9"
    )
    assert settled.exit_code == 0, settled.output
    _wait_until(lambda: atlas.state(deal) == "committed")
    process.terminate()
    assert process.wait(10) == 0
    shown = setup.run("show", deal["id"]).output
    assert (
        "step 1: payments charge: done, reference pay_9, according to an"
        " operator" in shown
    )


def test_other_commands_explain_what_is_wrong(setup: Setup) -> None:
    atlas, nova = setup.world.buyer(), setup.world.seller()
    deal = setup.world.accepted(atlas, nova)
    assert "Not possible" in setup.run("show", "txn_nothing").output
    assert "Not possible" in setup.run("show", "nonsense").output
    assert "not stuck" in setup.run("ask-again", deal["id"]).output
    assert (
        "never published"
        in setup.run("disable-template", "purchase-order", "9").output
    )
    assert (
        "1 open deals"
        in setup.run("disable-template", "purchase-order", "1").output
    )
    assert atlas.state(deal) == "cancelled"
    assert "Reason: template-disabled" in setup.run("show", deal["id"]).output


def test_a_missing_setting_does_not_print_the_others(setup: Setup) -> None:
    setup.change_settings("operator: prn_operator\n", "")
    answer = setup.run("show")
    assert "operator" in answer.output
    assert "api:api" not in answer.output


def test_what_a_service_can_do_must_be_said(setup: Setup) -> None:
    setup.change_settings("    recognises_repeats: true\n", "")
    assert "recognises_repeats" in setup.run("show").output


def test_mistakes_in_the_settings_file(setup: Setup) -> None:
    setup.change_settings("operator:", "erase_after: 3\noperator:")
    assert "unknown settings: ['erase_after']" in setup.run("show").output
    setup.environment["TRANSACTOR_SETTINGS_FILE"] = "/nowhere.yaml"
    assert "no settings file at /nowhere.yaml" in setup.run("show").output


def test_the_environment_wins_over_the_file(setup: Setup) -> None:
    setup.environment["TRANSACTOR_OPERATOR"] = "nonsense"
    assert "operator" in setup.run("show").output


def test_an_operator_restores_a_backup(
    setup: Setup, owner_url: str, tmp_path: Path
) -> None:
    folder = tmp_path / "list"
    folder.mkdir()
    atlas, nova = setup.world.buyer(), setup.world.seller()
    deal = setup.world.accepted(atlas, nova, quantity="1")
    helpers.ok(atlas.commit(deal))
    database = setup.world.exchange.database
    backup = Backup.take(database, owner_url)
    assert "not being restored" in setup.run("recover", "status").output

    backup.restore()
    setup.environment["TRANSACTOR_DATABASE_URL"] = make_url(
        database.engine.url
    ).render_as_string(hide_password=False)
    assert "recover start" in setup.run("recover", "status").output
    assert "TRANSACTOR_RECOVERY_LIST" in setup.run("recover", "start").output
    setup.environment["TRANSACTOR_RECOVERY_LIST"] = str(folder)
    assert "0 lost" in setup.run("recover", "start").output
    # Before the last step, a deal that began may still have ended for its
    # parties.
    status = setup.run("recover", "status")
    assert "recover finish" in status.output, status.output
    finished = setup.run("recover", "finish")
    assert "is open" in finished.output, finished.output

    process = setup.start_worker()
    _wait_until(lambda: atlas.state(deal) == "committed")
    _wait_until(lambda: any(folder.iterdir()))
    process.terminate()
    assert process.wait(10) == 0


def test_an_operator_erases_and_replaces_the_key(
    setup: Setup, tmp_path: Path
) -> None:
    atlas, nova = setup.world.buyer(), setup.world.seller()
    deal = setup.world.accepted(atlas, nova, quantity="1")
    assert "has ended" in setup.run("erase", deal["id"]).output
    helpers.ok(atlas.withdraw(deal))
    assert "Erased" in setup.run("erase", deal["id"]).output
    assert "erased" in setup.run("show", deal["id"]).output
    assert "Erased" in setup.run("erase-owner", nova.owner.id).output
    assert "Not possible" in setup.run("erase-owner", "prn_nobody").output

    new = tmp_path / "new.json"
    assert setup.run("create-key", str(new)).exit_code == 0
    assert (
        "is the next key" in setup.run("replace-receipt-key", str(new)).output
    )
    assert (
        setup.run("replace-receipt-key", str(tmp_path / "missing")).exit_code
        == 1
    )
    assert "are in order" in setup.run("check-log").output
