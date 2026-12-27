"""A simulation described in a YAML file.

The file names the agents, what they have, what they want and what goes wrong.
docs/simulation.md explains every field.
"""

from collections.abc import Iterator
import copy
from dataclasses import fields, is_dataclass
from datetime import timedelta
import importlib
import itertools
from pathlib import Path
import sys
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
)
import yaml

from barter.connector import owner_links
from barter.core.template import Template
from barter.protocol.amounts import Amount
from barter.protocol.ids import AssetName, PrincipalId, ServiceName
from barter.server import template_library
from barter.server.storage.database import Database
from barter.simulation.engine import (
    OPERATOR,
    Participant,
    Policy,
    Simulation,
)
from barter.simulation.fake_services import Fault

_YEARS = 3650
"""How many days a mandate lasts, which is longer than any simulation."""


def _at_most_one(faults: dict[Fault, float]) -> dict[Fault, float]:
    if sum(faults.values()) > 1:
        raise ValueError("the faults of a service add up to more than 1")
    return faults


type _Faults = Annotated[
    dict[Fault, Annotated[float, Field(ge=0, le=1)]],
    AfterValidator(_at_most_one),
]


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AgentGroup(_Part):
    """One agent, or many that follow the same policy.

    Attributes:
        policy: A class with an `act` method, as module:Class.
        settings: What the class is created with.
        count: With more than one, the agents are called name-1, name-2 and so
            on.
        has: What the owner has at the start. `sensor` is issued by the owner
            itself, `credits@operator` by the operator.
        limits: What the agent may give away, as ASSET:PER_DEAL:PER_PERIOD. A
            fourth number is the amount above which the owner is asked.
        listed: Others can find it.
        approves: How likely the owner approves when asked.
    """

    policy: str = Field(pattern=r"^[\w.]+:\w+$")
    settings: dict[str, Any] = Field(default_factory=dict[str, Any])
    count: int = Field(default=1, ge=1, le=10_000)
    # YAML reads 27.5 as a number, and an exact amount needs text.
    has: dict[str, Annotated[Amount, BeforeValidator(str)]] = Field(
        default_factory=dict[str, Amount]
    )
    limits: tuple[str, ...] = ()
    listed: bool = True
    approves: float = Field(default=1.0, ge=0, le=1)


class Scenario(_Part):
    """What one file says.

    Attributes:
        about: What this simulation is for.
        days: How long it lasts, in simulated time.
        agents: By name.
        templates: The kinds of deal, by the name of an installed template or as
            module:Class. Nothing means every installed one whose services are
            here.
        services: The outside services. For each, how likely each fault is.
        world: What every agent can see. The policies say what they need.
        measures: Functions that turn the finished simulation into numbers, as
            module:function.
        expect: Numbers that must come out: exact, or a lowest and a highest.
    """

    about: str
    days: float = Field(gt=0, le=_YEARS)
    agents: dict[str, AgentGroup]
    templates: tuple[str, ...] = ()
    services: dict[ServiceName, _Faults] = Field(
        default_factory=dict[ServiceName, dict[Fault, float]]
    )
    world: dict[str, Any] = Field(default_factory=dict[str, Any])
    measures: tuple[str, ...] = ()
    expect: dict[str, float | tuple[float, float]] = Field(
        default_factory=dict[str, float | tuple[float, float]]
    )


def read(file: Path) -> dict[str, Any]:
    """The content of the file, still without any check.

    The file can name code that lies next to it. So from now on, Python also
    looks for modules in its folder.

    Raises:
        ValueError: The file is not YAML with fields.
    """
    try:
        content = yaml.safe_load(file.read_text())
    except yaml.YAMLError as error:
        raise ValueError(f"{file} is not valid YAML: {error}") from error
    if not isinstance(content, dict):
        raise ValueError(f"{file} does not describe a simulation")
    folder = str(file.resolve().parent)
    if folder not in sys.path:
        sys.path.insert(0, folder)
    return TypeAdapter(dict[str, Any]).validate_python(content)


def variants(
    content: dict[str, Any],
) -> Iterator[tuple[dict[str, Any], Scenario]]:
    """Every scenario in the file, and what makes it differ from the others.

    Three fields of the file are used up here:

    - `defaults` holds fields that every agent has unless it says otherwise. The
      settings in it are only for agents without a policy of their own.
    - `cases` maps names to changes. Each case is a scenario of its own.
    - `vary` maps a path, such as agents.shop.count, to the values to try. All
      combinations are tried.

    Raises:
        ValueError: A path does not exist, or the content is not a scenario.
    """
    fixed = dict(content)
    any_fields = TypeAdapter(dict[str, dict[str, Any]])
    defaults = TypeAdapter(dict[str, Any]).validate_python(
        fixed.pop("defaults", {})
    )
    cases = any_fields.validate_python(fixed.pop("cases", {"": {}}))
    vary = TypeAdapter(dict[str, list[Any]]).validate_python(
        fixed.pop("vary", {})
    )
    for case, changes in cases.items():
        for values in itertools.product(*vary.values()):
            chosen = dict(zip(vary, values, strict=True))
            changed = change(fixed, changes | chosen)
            changed["agents"] = {
                name: _with_defaults(agent, defaults)
                for name, agent in any_fields.validate_python(
                    changed.get("agents", {})
                ).items()
            }
            name = {"case": case} if case else {}
            yield name | chosen, Scenario.model_validate(changed)


def change(content: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """A copy with other values at these paths, such as agents.shop.count."""
    changed = copy.deepcopy(content)
    for path, value in values.items():
        *parents, last = path.split(".")
        place: Any = changed
        for name in parents:
            if not isinstance(place, dict) or name not in place:
                raise ValueError(f"there is no {name} for {path}")
            place = place[name]  # pyright: ignore[reportUnknownVariableType]
        if not isinstance(place, dict):
            raise ValueError(f"{path} is not in a part with fields")
        place[last] = value
    return changed


def _with_defaults(
    agent: dict[str, Any], defaults: dict[str, Any]
) -> dict[str, Any]:
    settings = agent.get("settings", {})
    if "policy" not in agent:  # Another policy has other settings.
        settings = defaults.get("settings", {}) | settings
    return defaults | agent | {"settings": settings}


def open_simulation(
    scenario: Scenario, database: Database, *, seed: int, run: str
) -> Simulation:
    """Creates the exchange, and lets every agent join.

    Raises:
        ValueError: The scenario names something that does not exist.
    """
    templates = [_template(name) for name in scenario.templates] or [
        template
        for template in template_library.installed()
        if set(template.services) <= scenario.services.keys()
    ]
    simulation = Simulation(
        database,
        templates,
        scenario.services,
        seed=seed,
        run=run,
        world=scenario.world,
    )
    joined = [
        (_join(simulation, name, group), group)
        for name, group in _agents(scenario).items()
    ]
    owners = {each.name: each.principal for each, _ in joined}
    owners["operator"] = OPERATOR
    for participant, group in joined:
        mine = owners | {"": participant.principal}
        simulation.allow(
            participant,
            owner_links.mandate_body(
                [template.name for template in templates],
                [_full_limit(text, mine) for text in group.limits],
                "month",
                simulation.clock.now + timedelta(days=_YEARS),
            ),
        )
        for asset, quantity in group.has.items():
            name, _, issuer = asset.partition("@")
            if issuer == "operator":
                simulation.give(
                    participant.principal, AssetName(name), quantity
                )
            elif issuer == "":
                participant.issue(AssetName(name), quantity)
            else:
                raise ValueError(
                    f"{participant.name} can only start with units of its own"
                    f" or of the operator, not with {asset}"
                )
    return simulation


def _agents(scenario: Scenario) -> dict[str, AgentGroup]:
    found: dict[str, AgentGroup] = {}
    for group_name, group in scenario.agents.items():
        numbers = range(1, group.count + 1)
        for name in (
            [group_name]
            if group.count == 1
            else [f"{group_name}-{number}" for number in numbers]
        ):
            if name in found:
                raise ValueError(f"two agents are called {name}")
            found[name] = group
    return found


def _join(simulation: Simulation, name: str, group: AgentGroup) -> Participant:
    policy = _policy(name, group)
    return simulation.add(
        name, policy, listed=group.listed, approves=group.approves
    )


def _policy(name: str, group: AgentGroup) -> Policy:
    kind: Any = load(group.policy)
    try:
        if not bool(is_dataclass(kind)):  # `bool`, so that the type stays Any.
            return kind(**group.settings)
        known = {each.name for each in fields(kind) if each.init}
        # Pydantic would ignore these, and the agent would act differently.
        if unknown := group.settings.keys() - known:
            raise ValueError(
                f"{group.policy} has no setting {', '.join(sorted(unknown))}"
            )
        return TypeAdapter[Any](kind).validate_python(group.settings)
    except TypeError as error:
        raise ValueError(
            f"cannot create the policy of {name}: {error}"
        ) from error


def _full_limit(text: str, owners: dict[str, PrincipalId]) -> str:
    """Puts the ID of the issuer in the place of its name.

    Without any, it is the owner itself. EUR and other currencies have none.
    """
    asset, colon, amounts = text.partition(":")
    name, _, issuer = asset.partition("@")
    if name.isupper():
        return text
    if issuer not in owners:
        raise ValueError(f"nobody is called {issuer}, as in {text}")
    return f"{name}@{owners[issuer]}{colon}{amounts}"


def load(name: str) -> Any:
    """What `module:name` points to.

    Raises:
        ValueError: There is no such thing.
    """
    module, _, attribute = name.partition(":")
    try:
        return getattr(importlib.import_module(module), attribute)
    except (ImportError, AttributeError) as error:
        raise ValueError(f"cannot load {name}: {error}") from error


def _template(name: str) -> Template[Any]:
    if ":" in name:
        return load(name)()
    return template_library.installed([name])[0]
