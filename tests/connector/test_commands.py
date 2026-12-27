"""The commands for agents and their owners."""

import json
from pathlib import Path
import subprocess
import sys

import pytest
import typer
from typer.testing import CliRunner

from barter.cli import app
from barter.protocol.api import RequestId
from barter.protocol.changes import (
    AddStockSystem,
    ChangeUnits,
    GiveMandate,
    RemoveStockSystem,
    ReviewDeals,
    Revoke,
)
from barter.protocol.ids import RoleName, TemplateName
from barter.protocol.keys import PrivateKey
from tests.connector import helpers
from tests.connector.helpers import ORDER
from tests.server import helpers as server_helpers
from tests.server.helpers import World

AGENT = "agt_" + "0" * 26
AT = ["--exchange", "https://exchange.example"]


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    pages: list[str] = []

    def launch(url: str) -> int:
        pages.append(url)
        return 0

    monkeypatch.setattr(typer, "launch", launch)
    return pages


def test_owners_commands_open_a_page_with_that_change(
    opened: list[str],
) -> None:
    runs: list[tuple[list[str], type]] = [
        (["approve"], ReviewDeals),
        (["revoke", AGENT, "--key"], Revoke),
        (["issue", "sensor", "5"], ChangeUnits),
        (["remove", "sensor", "5"], ChangeUnits),
        (["remove-stock-system", "warehouse"], RemoveStockSystem),
        (["give-mandate", AGENT, "--template", "refund"], GiveMandate),
    ]
    for command, kind in runs:
        result = CliRunner().invoke(app, [*command, *AT])
        assert result.exit_code == 0, result.output
        assert opened[-1].startswith("https://exchange.example/confirm?change=")
        assert opened[-1] in result.output
        assert type(helpers.change_in(opened[-1])) is kind
    assert len(opened) == len(runs)


def test_a_mandate_from_the_command_line_works(
    world: World, tmp_path: Path, opened: list[str]
) -> None:
    buyer, _ = helpers.buyer_and_seller(world, tmp_path, give=False)
    url = str(world.http.base_url).rstrip("/")
    command = [
        "give-mandate",
        buyer.id,
        "--exchange",
        url,
        "--template",
        "purchase-order",
    ]
    command += [
        "--limit",
        "EUR:1500:3000:500",
        "--limit",
        "USD:1:2",
        "--period",
        "week",
    ]
    result = CliRunner().invoke(app, command)
    assert result.exit_code == 0, result.output
    server_helpers.ok(buyer.owner.confirm(helpers.change_in(opened[0])))
    mandate = buyer.open()._client.mandate().mandate  # pyright: ignore[reportPrivateUsage]
    assert mandate["period"] == "week"
    assert mandate["limits"] == [
        {
            "asset": "EUR",
            "per_deal": "1500",
            "per_period": "3000",
            "approval_above": "500",
        },
        {
            "asset": "USD",
            "per_deal": "1",
            "per_period": "2",
            "approval_above": None,
        },
    ]


@pytest.mark.parametrize(
    "command",
    [
        ["give-mandate", AGENT, "--template", "refund", "--limit", "EUR:5"],
        ["give-mandate", AGENT, "--template", "refund", "--limit", "EUR:x:5"],
        ["give-mandate", "nobody", "--template", "refund"],
        ["issue", "sensor", "1,5"],
        ["revoke", "nobody", "--key"],
        ["add-stock-system", "x"],
        ["approve", "--exchange", "http://exchange.example"],
        ["join", "--name", "x", "--home", __file__],
        ["watch", "--home", "unused", "--", "no-such-program"],
        ["create-key", __file__],
    ],
)
def test_mistakes_are_explained_and_open_nothing(
    command: list[str], opened: list[str]
) -> None:
    owners = {"give-mandate", "issue", "revoke", "add-stock-system"}
    where = AT if command[0] in owners else []
    if command[0] == "join":
        where = AT[-1:]
    result = CliRunner().invoke(app, [*command, *where])
    assert result.exit_code == 1
    assert result.output.startswith("Not possible:")
    assert opened == []


def test_a_stock_system_code(world: World, opened: list[str]) -> None:
    code = world.join("warehouse")
    result = CliRunner().invoke(app, ["add-stock-system", code, *AT])
    assert result.exit_code == 0, result.output
    assert helpers.change_in(opened[0]) == AddStockSystem(code=code)


SMALL_INSTALL = """
import sys
MISSING = {"sqlalchemy", "fastapi", "jinja2", "psycopg", "structlog", "alembic"}
MISSING.add("pydantic_settings")
class Missing:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in MISSING:
            raise ModuleNotFoundError(name)
sys.meta_path.insert(0, Missing())
from barter.cli import app
app()
"""


def test_a_receipt_is_checked_offline_and_without_the_server_packages(
    world: World, tmp_path: Path
) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas = buyer.open()
    order = (
        TemplateName("purchase-order"),
        ORDER,
        {RoleName("seller"): seller.id},
    )
    deal = atlas.create(RequestId("r"), *order)
    atlas.propose(deal.transaction, deal.hash)
    atlas.back_out(deal.transaction, deal.hash)
    saved = buyer.home.receipt_file(deal.transaction)

    def verify(
        file: Path, *more: str, home: Path = buyer.home.folder
    ) -> tuple[int, str]:
        done = subprocess.run(  # noqa: S603
            [sys.executable, "-c", SMALL_INSTALL, "verify", str(file), *more],
            env={"BARTER_HOME": str(home), "HOME": str(tmp_path)},
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        return done.returncode, done.stdout + done.stderr

    assert verify(saved) == (
        0,
        f"Genuine. {deal.transaction} ended as cancelled.\n",
    )
    key = world.exchange.key.public.id
    nowhere = tmp_path / "nowhere"
    assert verify(saved, "--exchange-key", key, home=nowhere)[0] == 0
    assert not nowhere.exists()
    assert "Say which exchange" in verify(saved, home=nowhere)[1]
    other = PrivateKey.generate().public.id
    assert "was signed by" in verify(saved, "--exchange-key", other)[1]

    changed = json.loads(saved.read_text())
    changed["content"]["terms"]["quantity"] = "1"
    fake = tmp_path / "fake.json"
    fake.write_text(json.dumps(changed))
    assert "not genuine" in verify(fake)[1]
    fake.write_text("{}")
    assert verify(fake)[0] == 1
