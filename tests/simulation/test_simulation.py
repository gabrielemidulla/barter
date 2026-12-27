"""Short simulations on a real Postgres, and mistakes the audit must notice."""

from collections.abc import Callable
from datetime import timedelta
import json
from pathlib import Path
import signal
import subprocess
import sys
import time

from pydantic import JsonValue
import pytest
from sqlalchemy import Connection, create_engine, select, text, update
from typer.testing import CliRunner, Result

from transactor.cli import app
from transactor.core import transitions
from transactor.core.deal import Deal
from transactor.core.ledger import Release
from transactor.protocol import receipts
from transactor.protocol.amounts import Amount
from transactor.protocol.ids import AssetName, TransactionId
from transactor.protocol.receipts import Outcome
from transactor.server import template_library
from transactor.server.operations import agreements
from transactor.server.storage import jobs, tables
from transactor.server.storage.log import START, Entry
from transactor.simulation import audit, report, runs, scenario
from transactor.simulation.engine import EXCHANGE, Participant, Simulation
from transactor.simulation.fake_services import Fault
from transactor.simulation.scenario import Scenario
from transactor.templates.listing import Listing
from transactor.templates.purchase_order import PAYMENTS

SIMULATIONS = Path(__file__).parents[2] / "examples" / "simulations"
MARKET = str(SIMULATIONS / "market.yaml")

# A slow machine needs more than the usual minute for a whole market.
pytestmark = pytest.mark.timeout(300)

TROUBLE = {
    Fault.FAIL: 0.25,
    Fault.LOSE_CALL: 0.1,
    Fault.LOSE_ANSWER: 0.1,
    Fault.TAKE_TIME: 0.1,
}


def market(faults: dict[Fault, float], count: int = 6) -> Scenario:
    """Six shops and six buyers, from the file that everyone can run."""
    content = scenario.change(
        scenario.read(SIMULATIONS / "market.yaml"),
        {
            "services.payments": faults,
            "services.fulfilment": faults,
            "agents.shop.count": count,
            "agents.buyer.count": count,
        },
    )
    [(_, only)] = scenario.variants(content)
    return only


def trade(
    server: str,
    check: Callable[[Simulation], None],
    *,
    seed: int = 1,
    days: int = 12,
    steps: int = 1,
) -> dict[str, JsonValue]:
    """A small market where a lot goes wrong.

    Every short run ends with an audit.
    """
    with runs.fresh_database(server) as database:
        simulation = scenario.open_simulation(
            market(TROUBLE), database, seed=seed, run="test"
        )
        for _ in range(steps):
            simulation.run(timedelta(days=days) / steps)
        assert audit.find_problems(simulation) == []
        check(simulation)
        return report.summary(simulation)


def nothing(_: Simulation) -> None: ...


def test_a_market_where_much_goes_wrong(postgres: str) -> None:
    def check(simulation: Simulation) -> None:
        assert simulation.faults.keys() == TROUBLE.keys()
        assert simulation.settled > 0
        receipts = [
            r for each in simulation.participants for r in each.records.kept
        ]
        assert len(receipts) > 100

    found = trade(postgres, check, seed=2, days=18)
    deals = found["deals"]
    assert isinstance(deals, dict)
    assert deals.keys() == {
        template.name for template in template_library.installed()
    } - {"trade"}
    orders = deals["purchase-order"]
    assert isinstance(orders, dict)
    assert {"committed", "cancelled", "rolled-back"} <= orders.keys()


def test_the_same_seed_repeats_exactly(postgres: str) -> None:
    first = trade(postgres, nothing, days=6)
    assert trade(postgres, nothing, days=6, steps=144) == first
    assert (
        trade(postgres, nothing, days=6, seed=2)["last_hash"]
        != first["last_hash"]
    )


def test_the_audit_notices_mistakes(postgres: str) -> None:
    def spoil(simulation: Simulation) -> None:
        payments = simulation.services[PAYMENTS]
        payments.happened.append(payments.happened[0])
        assert audit.find_problems(simulation) == [
            "an outside service did the same thing twice"
        ]
        payments.happened.pop()

        lost = payments.happened.pop()
        assert any(
            "than the outside services" in problem
            for problem in audit.find_problems(simulation)
        )
        payments.happened.append(lost)

        # Everyone signed a committed deal, so everyone needs its receipt.
        key = simulation.exchange.key.public
        records, transaction = next(
            (each.records, transaction)
            for each in simulation.participants
            for transaction, info in each.records.kept.items()
            if receipts.verify(info.token, key, info.content).outcome
            is Outcome.COMMITTED
        )
        receipt = records.kept.pop(transaction)
        assert [
            problem
            for problem in audit.find_problems(simulation)
            if f"no receipt of {transaction}" in problem
        ]
        records.kept[transaction] = receipt
        assert audit.find_problems(simulation) == []

        def steal(connection: Connection) -> None:
            connection.execute(
                update(tables.balances)
                .where(
                    tables.balances.c.asset.startswith("credits@"),
                    tables.balances.c.total > Amount(1),
                )
                .values(total=tables.balances.c.total - Amount(1))
            )

        simulation.exchange.database.run(steal)
        found = audit.find_problems(simulation)
        assert "the balances do not follow from the movements" in found
        assert any(
            "units of credits@prn_operator do not add up" in problem
            for problem in found
        )

        def rewrite(connection: Connection) -> None:
            connection.execute(
                text(
                    "UPDATE log SET entry = replace(entry, 'proposed',"
                    " 'accepted')"
                )
            )

        simulation.exchange.database.run(rewrite)
        assert "the log is broken" in audit.find_problems(simulation)[0]

    trade(postgres, spoil, days=6)


def found_after(server: str, days: int = 8) -> str:
    """What the audit says about a short run on a server that has a mistake."""
    with runs.fresh_database(server) as database:
        simulation = scenario.open_simulation(
            market({}, count=4), database, seed=1, run="test"
        )
        simulation.run(timedelta(days=days))
        return "\n".join(audit.find_problems(simulation))


def test_the_audit_notices_deals_that_move_nothing(
    postgres: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def give_back(deal: Deal) -> tuple[Release, ...]:
        return tuple(
            Release(h.asset, h.source, h.quantity) for h in deal.plan.moves
        )

    monkeypatch.setattr(transitions, "transfers", give_back)
    assert "did not move what it says" in found_after(postgres)


def test_the_audit_notices_forgotten_deals(
    postgres: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forget(*_: object) -> None: ...

    monkeypatch.setattr(jobs, "add", forget)
    monkeypatch.setattr(agreements, "expire_due", forget)
    text = found_after(postgres)
    assert "was forgotten halfway" in text


def test_the_audit_compares_movements_with_the_log(postgres: str) -> None:
    def rewrite(simulation: Simulation) -> None:
        def work(connection: Connection) -> None:
            text_of = tables.movements.c.changes
            row = connection.execute(
                select(tables.movements).where(text_of.contains("credits"))
            ).first()
            assert row is not None
            changed = row.changes.replace(
                '"quantity":"1000"', '"quantity":"2000"'
            )
            assert changed != row.changes
            connection.execute(
                update(tables.movements)
                .where(tables.movements.c.position == row.position)
                .values(changes=changed)
            )

        simulation.exchange.database.run(work)
        assert "are not what was logged" in audit.find_problems(simulation)[0]

    trade(postgres, rewrite, days=2)


class Lister:
    """The smallest useful agent: it puts one thing on show."""

    def __init__(self) -> None:
        self.listing: TransactionId | None = None

    def act(self, me: Participant) -> timedelta:
        if self.listing is None:
            terms: dict[str, JsonValue] = {
                "description": "A sensor for heat.",
                "item": "sensor",
                "unit_price": {"amount": "27", "currency": "EUR"},
            }
            deal = me.create(Listing.name, terms)
            assert deal is not None
            self.listing = deal.transaction
            me.issue(AssetName("sensor"), Amount(5))
            me.agent.propose(deal.transaction, deal.hash)
            me.agent.commit(deal.transaction, deal.hash, 0)
        return timedelta(days=1)


def test_an_agent_of_your_own(postgres: str) -> None:
    with runs.fresh_database(postgres) as database:
        simulation = Simulation(database, [Listing()])
        policy = Lister()
        mandate: dict[str, JsonValue] = {
            "templates": ["listing"],
            "limits": [],
            "period": "day",
            "expires_at": "2030-01-01T00:00:00.000000Z",
        }
        me = simulation.add("lister", policy, mandate)
        simulation.run(timedelta(days=2))
        assert audit.find_problems(simulation) == []
        assert policy.listing is not None
        receipt, _, _ = me.agent.receipt(policy.listing)
        assert receipt.simulated
        assert receipt.envelope.exchange == EXCHANGE


def databases(server: str) -> set[str]:
    admin = create_engine(server)
    with admin.connect() as connection:
        names = set(
            connection.execute(
                text("SELECT datname FROM pg_database")
            ).scalars()
        )
    admin.dispose()
    return names


@pytest.mark.parametrize("ending", [signal.SIGTERM, signal.SIGINT])
def test_stopping_it_leaves_no_database(
    postgres: str, ending: signal.Signals
) -> None:
    before = databases(postgres)
    # Started by a shell in the background, this test would ignore Ctrl-C, and
    # so would its child.
    program = (
        "import signal; signal.signal(signal.SIGINT,"
        " signal.default_int_handler); from transactor.cli import app; app()"
    )
    command = [sys.executable, "-c", program]
    process = subprocess.Popen(  # noqa: S603
        [*command, "simulate", MARKET, "--server", postgres]
    )
    until = time.monotonic() + 30
    while databases(postgres) == before and time.monotonic() < until:
        time.sleep(0.1)
    assert databases(postgres) > before
    time.sleep(1)
    process.send_signal(ending)
    assert process.wait(30) != 0
    assert databases(postgres) == before


def simulate(server: str, *options: str) -> Result:
    command = [
        "simulate",
        MARKET,
        "--server",
        server,
        "--set",
        "agents.shop.count=2",
        "--set",
        "agents.buyer.count=2",
        "--set",
        "days=3",
        *options,
    ]
    return CliRunner().invoke(app, command)


def test_the_command_leaves_files_but_no_database(
    postgres: str, tmp_path: Path
) -> None:
    before = databases(postgres)
    result = simulate(postgres, "--output", str(tmp_path))
    assert result.exit_code == 0, result.output
    assert "Everything adds up." in result.output
    assert databases(postgres) == before

    [folder] = tmp_path.iterdir()
    last = START
    lines = (folder / "log.jsonl").read_text().splitlines()
    for entry in map(Entry.model_validate_json, lines):
        assert entry.previous == last
        last = entry.hash()
    found = json.loads((folder / "result.json").read_text())
    summary = found["summary"]
    assert (summary["last_hash"], summary["log_entries"]) == (last, len(lines))
    assert found["problems"] == []
    deals = [
        json.loads(line)
        for line in (folder / "deals.jsonl").read_text().splitlines()
    ]
    assert {"listing"} <= {deal["template"] for deal in deals}


def test_a_server_that_cannot_be_used() -> None:
    for server in (
        "localhost:5432",
        "postgresql+psycopg://nobody:x@127.0.0.1:9/x",
    ):
        result = simulate(server)
        assert result.exit_code == 1
        assert result.output.startswith(
            "Not possible: cannot use this Postgres server."
        )


def test_the_template_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = CliRunner().invoke(app, ["test-template"])
    assert good.exit_code == 0, good.output
    assert "purchase-order version 1" in good.output

    (tmp_path / "my_deals.py").write_text(
        "from dataclasses import replace\n"
        "from transactor.simulation.template_check.examples import ("
        "LISTING, REFUND)\n"
        "GOOD = LISTING\n"
        "BAD = replace(REFUND, after=LISTING)\n"
    )
    monkeypatch.chdir(tmp_path)
    one = CliRunner().invoke(app, ["test-template", "my_deals:GOOD"])
    assert one.exit_code == 0, one.output
    both = CliRunner().invoke(app, ["test-template", "my_deals:BAD"])
    assert both.exit_code == 1
    assert "FAILED" in both.output
    missing = CliRunner().invoke(app, ["test-template", "my_deals:NOTHING"])
    assert missing.exit_code == 1
    assert "there is no Example" in missing.output
