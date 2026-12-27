"""Real connectors with their own folders, joined to a real server."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import re
import threading
from typing import Any

import httpx2
from mcp import Client as McpClient
from mcp.types import TextContent

from tests.helpers import NOW
from tests.server import helpers
from tests.server.helpers import Principal, World
from transactor.connector import agent, joining
from transactor.connector.agent import Agent
from transactor.connector.agent_folder import AgentFolder
from transactor.connector.tools import server
from transactor.protocol import changes
from transactor.protocol.api import Label
from transactor.protocol.changes import AddAgent, Change
from transactor.protocol.ids import AgentId, AssetName, PrincipalId
from transactor.server.operations import assets, people

ORDER: dict[str, Any] = {
    "item": "sensor",
    "quantity": "50",
    "unit_price": {"amount": "27", "currency": "EUR"},
}


class Wire(httpx2.BaseTransport):
    """The network, with places to look at it and to break it."""

    def __init__(self) -> None:
        self._real = httpx2.HTTPTransport()
        self.sent: list[httpx2.Request] = []
        self.answered: list[bytes] = []
        self.before: Callable[[httpx2.Request], None] = lambda _: None
        self.change: Callable[
            [httpx2.Request, httpx2.Response], httpx2.Response
        ] = lambda _, a: a

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        self.before(request)
        self.sent.append(request)
        answer = self._real.handle_request(request)
        content = answer.read()
        answer.close()
        self.answered.append(content)
        plain = httpx2.Response(
            answer.status_code, headers=answer.headers, content=content
        )
        return self.change(request, plain)

    def signatures(self) -> int:
        """How many signed statements left this machine."""
        return sum(
            request.url.path.endswith("/statements") for request in self.sent
        )


@dataclass
class Machine:
    """One agent's machine."""

    home: AgentFolder
    owner: Principal
    name: str
    wire: Wire = field(default_factory=Wire)
    clock: Callable[[], datetime] = lambda: NOW

    def __post_init__(self) -> None:
        self.http = httpx2.Client(transport=self.wire, timeout=10)

    def open(self) -> Agent:
        return agent.open_agent(self.home, self.http, clock=self.clock)

    @property
    def id(self) -> AgentId:
        known = self.home.known()
        assert known is not None
        assert known.agent is not None
        return known.agent.id


def change_in(text: str) -> Change:
    found = re.search(r"/confirm\?change=([\w-]+)", text)
    assert found, text
    return changes.read_change(found[1])


def join(world: World, folder: Path, name: str, **mandate: Any) -> Machine:
    """The agent asks, and its owner opens the link and confirms."""
    owner = world.principal(f"{name}-owner")
    machine = Machine(
        AgentFolder(folder / name), owner, name, clock=world.exchange.clock
    )

    def confirm(text: str) -> None:
        change = change_in(text)
        assert isinstance(change, AddAgent)
        assert change.code in text
        helpers.ok(owner.confirm(change))

    url = str(world.http.base_url).rstrip("/")
    joining.join(
        machine.home, machine.http, url, Label(name), listed=True, say=confirm
    )
    if mandate.pop("give", True):
        give_mandate(world, machine, **mandate)
    return machine


def give_mandate(world: World, machine: Machine, **changes: Any) -> None:
    mandate: dict[str, Any] = {
        "templates": ["purchase-order", "refund"],
        "limits": [
            {"asset": "EUR", "per_deal": "1500", "per_period": "3000"},
            helpers.CREDITS_LIMIT,
        ],
        "period": "month",
        "expires_at": "2027-12-26T00:00:00.000000Z",
    }
    people.give_mandate(world.exchange, machine.id, mandate | changes)


def buyer_and_seller(
    world: World, folder: Path, **mandate: Any
) -> tuple[Machine, Machine]:
    buyer, seller = (
        join(world, folder, "atlas", **mandate),
        join(world, folder, "nova"),
    )
    helpers.ok(buyer.owner.issue("budget-eur", "5000"))
    helpers.ok(seller.owner.issue("sensor", "100"))
    return buyer, seller


@dataclass
class Model:
    """What an AI model does: it calls tools and reads the answers."""

    client: McpClient
    read: list[str] = field(default_factory=list[str])

    async def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        answer = await self.client.call_tool(tool, arguments)
        text = "".join(
            part.text
            for part in answer.content
            if isinstance(part, TextContent)
        )
        self.read.append(text)
        assert not answer.is_error, text
        assert answer.structured_content is not None
        return answer.structured_content

    async def fail(self, tool: str, **arguments: Any) -> str:
        answer = await self.client.call_tool(tool, arguments)
        text = "".join(
            part.text
            for part in answer.content
            if isinstance(part, TextContent)
        )
        self.read.append(text)
        assert answer.is_error, text
        return text

    async def news(self) -> dict[str, Any]:
        return await self.call("get_news")

    async def step(
        self, tool: str, deal: dict[str, Any], **more: Any
    ) -> dict[str, Any]:
        return await self.call(
            tool, transaction=deal["transaction"], hash=deal["hash"], **more
        )

    async def answer(
        self, tool: str, deal: dict[str, Any], **more: Any
    ) -> dict[str, Any]:
        """Read someone else's offer, then sign."""
        seen = await self.call(
            "preview_transaction", transaction=deal["transaction"]
        )
        return await self.step(tool, seen, **more)


def model(machine: Machine) -> McpClient:
    """An MCP client that is connected directly, without a second process."""
    return McpClient(server.build_server(machine.open()))


def balance(world: World, owner: PrincipalId, asset: str) -> str:
    rows = assets.read_balances(world.exchange, owner)
    found = [
        row
        for row in rows
        if (row.asset.name, row.account) == (AssetName(asset), "main")
    ]
    return str(found[0].total) if found else "0"


def in_background(action: Callable[[], Any]) -> threading.Thread:
    thread = threading.Thread(target=action)
    thread.start()
    return thread
