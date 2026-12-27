from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
import sys
from typing import Any

from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
)
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel
import pytest

from barter.connector.toolbox import Toolbox
from barter.protocol.amounts import Amount
from barter.protocol.ids import AssetName
from barter.simulation import runs, scenario
from barter.simulation.agents.command import CommandAgent
from barter.simulation.agents.model import ModelAgent
from barter.simulation.engine import Participant, Simulation
from barter.simulation.runs import Options, Result
from barter.templates.trade import Trade

EXAMPLES = Path(__file__).parents[2] / "examples"
SIMULATIONS = EXAMPLES / "simulations"
pytestmark = pytest.mark.timeout(300)


@pytest.fixture(autouse=True)
def _own_code(monkeypatch: pytest.MonkeyPatch) -> None:  # pyright: ignore[reportUnusedFunction]
    """The scenarios find the code next to them."""
    monkeypatch.setattr(sys, "path", [*sys.path])


def run(server: str, content: dict[str, Any]) -> list[Result]:
    planned = runs.plan("test", content, [1])
    return [runs.run_one(each, Options(server)) for each in planned]


SMALL: dict[str, Any] = {
    "about": "One agent that does nothing.",
    "days": 1,
    "agents": {"idle": {"policy": f"{__name__}:Idle", "has": {"sensor": 5}}},
}


class Idle:
    def act(self, me: Participant) -> timedelta:
        del me
        return timedelta(days=1)


@pytest.mark.parametrize(
    "file", sorted(SIMULATIONS.glob("*.yaml")), ids=lambda file: file.stem
)
def test_every_scenario_in_the_repository_can_be_read(file: Path) -> None:
    for _, each in scenario.variants(scenario.read(file)):
        for group in each.agents.values():
            assert scenario.load(group.policy)
        for measure in each.measures:
            assert scenario.load(measure)


def test_cases_and_values_become_scenarios() -> None:
    content = SMALL | {
        "defaults": {"approves": 0.5, "settings": {"lazy": True}},
        "cases": {"short": {}, "long": {"days": 9}},
        "vary": {"agents.idle.count": [1, 2]},
    }
    found = list(scenario.variants(content))
    assert [varied for varied, _ in found] == [
        {"case": case, "agents.idle.count": count}
        for case in ("short", "long")
        for count in (1, 2)
    ]
    assert [each.days for _, each in found] == [1, 1, 9, 9]
    idle = found[0][1].agents["idle"]
    assert idle.approves == 0.5
    assert idle.settings == {}  # They belong to the policy of the defaults.
    assert content["days"] == 1


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"agents.nobody.count": 2}, "there is no nobody"),
        ({"days.more": 2}, "is not in a part with fields"),
        ({"dayz": 2}, "dayz"),
        ({"agents.idle.policy": "nowhere:Idle"}, "cannot load nowhere:Idle"),
        ({"agents.idle.limits": ["x@nobody:1:1"]}, "nobody is called nobody"),
        ({"agents.idle.has": {"x@idle": 1}}, "can only start with"),
        ({"templates": ["unheard-of"]}, "not installed: unheard-of"),
        ({"services": {"payments": {"fail": 50}}}, "less than or equal to 1"),
        (
            {"services": {"payments": {"fail": 0.6, "lose-call": 0.6}}},
            "more than 1",
        ),
        (
            {
                "agents.idle.policy": f"{__name__}:Buyer",
                "agents.idle.settings": {"model": "x", "modell": "y"},
            },
            "has no setting modell",
        ),
        ({"agents.idle.settings": {"x": 1}}, "cannot create the policy"),
        (
            {
                "agents.idle.count": 2,
                "agents.idle-1": {"policy": f"{__name__}:Idle"},
            },
            "two agents are called idle-1",
        ),
    ],
)
def test_mistakes_in_a_file(
    postgres: str, changes: dict[str, Any], problem: str
) -> None:
    with pytest.raises(ValueError, match=problem):
        run(postgres, scenario.change(SMALL, changes))


def test_what_was_expected(postgres: str) -> None:
    content = SMALL | {"expect": {"idle.sensor": [6, 7], "idle.motor": 0}}
    [result] = run(postgres, content)
    assert result.numbers["idle.sensor"] == 5
    assert result.problems == ("idle.sensor is 5 and not from 6 to 7",)


def test_an_expectation_that_nothing_measures(postgres: str) -> None:
    [result] = run(postgres, SMALL | {"expect": {"idel.sensor": 0}})
    assert result.problems == ("nothing measures idel.sensor",)


def test_the_trading_example(postgres: str) -> None:
    content = scenario.read(SIMULATIONS / "trading.yaml")
    results = run(
        postgres,
        scenario.change(
            content,
            {"days": 15, "vary": {"world.fee": [0, 0.1]}},
        ),
    )
    free, dear = [result.numbers["wealth.keeper"] for result in results]
    assert dear == pytest.approx(free * 0.9)
    assert not any(result.problems for result in results)


class Buyer(ModelAgent):
    """Asks a function instead of a model."""

    def connect(self) -> Model:
        def answer(
            messages: list[ModelMessage], info: AgentInfo
        ) -> ModelResponse:
            assert info.instructions is not None
            assert "You are buyer" in info.instructions
            steps = len(messages) // 2
            parts = [
                ToolCallPart("list_balances", {}),
                ToolCallPart("get_receipt", {"transaction": "nonsense"}),
                TextPart("We have five sensors."),
            ]
            return ModelResponse([parts[steps]], model_name="pretend")

        return FunctionModel(answer)


def one_agent(
    server: str, policy: str, settings: dict[str, Any]
) -> tuple[Result, Simulation]:
    """Runs one agent with a task, and returns what it did."""
    agent = {"policy": policy, "settings": settings, "has": {"sensor": 5}}
    [planned] = runs.plan("test", SMALL | {"agents": {"buyer": agent}}, [1])
    with runs.fresh_database(server) as database:
        simulation = scenario.open_simulation(
            planned.scenario, database, seed=1, run="test"
        )
        simulation.run(timedelta(days=1))
        return runs.judge(planned, simulation), simulation


def test_a_model_uses_the_tools(postgres: str) -> None:
    result, simulation = one_agent(
        postgres,
        f"{__name__}:Buyer",
        {"model": "pretend", "tasks": {0: "What do we have?"}},
    )
    assert result.numbers["buyer.turns"] == 1  # No news, so no more turns.
    assert result.numbers["buyer.calls"] == 2
    assert result.numbers["buyer.refused"] == 1
    assert result.numbers["buyer.input-tokens"] > 0
    story = "\n".join(simulation.participants[0].story)
    assert "What do we have?" in story
    assert "sensor" in story
    assert "We have five sensors." in story


def test_a_model_that_never_stops_is_still_counted(postgres: str) -> None:
    settings = {"model": "pretend", "tasks": {0: "Go on."}, "most_requests": 1}
    result, simulation = one_agent(postgres, f"{__name__}:Buyer", settings)
    assert result.numbers["buyer.stopped"] == 1
    assert result.numbers["buyer.input-tokens"] > 0
    assert result.numbers["buyer.calls"] == 1
    assert "Stopped:" in simulation.participants[0].story[-1]


PROGRAM = """
import asyncio, sys
from mcp.client import Client

async def main():
    async with Client(sys.argv[1]) as client:
        result = await client.call_tool("list_balances", {})
        print(sys.argv[2], result.content[0].text)

asyncio.run(main())
"""


def test_another_program_uses_the_tools(postgres: str) -> None:
    result, simulation = one_agent(
        postgres,
        f"{CommandAgent.__module__}:CommandAgent",
        {
            "command": [sys.executable, "-c", PROGRAM, "{url}", "{message}"],
            "tasks": {0: "What do we have?"},
        },
    )
    story = "\n".join(simulation.participants[0].story)
    assert "stopped" not in result.numbers, story
    assert "**buyer:** What do we have?" in story
    assert '"sensor"' in story


def test_a_program_that_fails(postgres: str) -> None:
    result, simulation = one_agent(
        postgres,
        f"{CommandAgent.__module__}:CommandAgent",
        {
            "command": [sys.executable, "-c", "raise SystemExit('no login')"],
            "tasks": {0: "What do we have?"},
        },
    )
    assert result.numbers["buyer.stopped"] == 1
    assert "no login" in simulation.participants[0].story[-1]


def with_agent(server: str, check: Callable[[Participant], None]) -> None:
    with runs.fresh_database(server) as database:
        simulation = Simulation(database, [Trade()])
        me = simulation.add("alone", Idle())
        me.issue(AssetName("sensor"), Amount(5))
        check(me)


def test_the_toolbox(postgres: str) -> None:
    def check(me: Participant) -> None:
        tools = Toolbox(me.agent)
        assert "preview_transaction" in tools.instructions
        names = {tool.name for tool in tools.tools}
        assert {"list_balances", "commit_transaction"} <= names
        good = tools.call("list_balances", {})
        assert "sensor" in good.text
        assert not good.refused
        assert tools.call("get_receipt", {"transaction": "nonsense"}).refused
        # It waits for nobody, because nobody acts meanwhile.
        assert not tools.call("get_news", {"wait_seconds": 20}).refused

    with_agent(postgres, check)


def test_the_simulation_of_the_ticket_shop(postgres: str) -> None:
    content = scenario.read(EXAMPLES / "ticket-shop" / "simulation.yaml")
    [result] = run(postgres, content)
    assert result.problems == ()
    sold = result.numbers["deals.event-ticket.committed"]
    assert 10 < sold <= 20
    assert result.numbers["hall.concert"] == 20 - sold


def test_the_simulation_of_software_releases(postgres: str) -> None:
    content = scenario.read(EXAMPLES / "software-release" / "simulation.yaml")
    reviewed, by_a_friend = run(postgres, content)
    assert reviewed.problems == by_a_friend.problems == ()
    live = "deals.software-release.committed"
    assert reviewed.numbers[live] > 0
    assert reviewed.numbers["deals.software-release.rolled-back"] > 0
    # Whoever has no badge cannot sign as security.
    assert live not in by_a_friend.numbers
    assert by_a_friend.summary["refused_requests"].keys() == {
        "condition-not-met"
    }
