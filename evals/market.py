"""A real exchange for a trial, on a real clock.

It has a server, a worker and the real templates.
"""

from collections import deque
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
import threading
from typing import Any

import httpx2
from testcontainers.community.postgres import PostgresContainer

from tests.connector import helpers
from tests.connector.helpers import Machine
from tests.helpers import EXCHANGE, OPERATOR_ID
from tests.server import helpers as server_helpers
from tests.server.helpers import Clock, RunningServer, World
from transactor.connector import joining
from transactor.protocol import base
from transactor.protocol.ids import PrincipalId, ServiceName
from transactor.protocol.keys import PrivateKey
from transactor.server import exchange
from transactor.server.exchange import Exchange
from transactor.server.operations import assets, people
from transactor.server.storage import log, migrate
from transactor.server.storage.database import Database
from transactor.server.template_library import Library
from transactor.server.worker.loop import Worker
from transactor.simulation.fake_services import FakeService, Fault
from transactor.simulation.market import SERVICES, TEMPLATES

_MIGRATING = threading.Lock()  # Alembic can only do one at a time.


@dataclass
class Market:
    world: World
    services: dict[ServiceName, FakeService]
    folder: Path

    def join(
        self, name: str, *, ask_above: str | None = None, **units: str
    ) -> Machine:
        """An agent and its owner.

        `units` is what the owner has, such as sensor="100".
        """
        limit: dict[str, Any] = {
            "asset": "EUR",
            "per_deal": "1500",
            "per_period": "5000",
        }
        if ask_above is not None:
            limit["approval_above"] = ask_above
        machine = helpers.join(
            self.world,
            self.folder,
            name,
            templates=[template.name for template in TEMPLATES],
            limits=[limit, server_helpers.CREDITS_LIMIT],
            expires_at=base.write_time(
                exchange.real_time() + timedelta(days=300)
            ),
        )
        for asset, quantity in units.items():
            if asset == "credits":
                given = self.world.operator.issue(
                    asset, quantity, owner=machine.owner.id
                )
            else:
                given = machine.owner.issue(asset.replace("_", "-"), quantity)
            server_helpers.ok(given)
        return machine

    def break_next(self, service: str, fault: Fault, why: str) -> None:
        found = self.services[ServiceName(service)]
        found.why, found.faults = why, deque([fault])

    def approve_all(self, machine: Machine) -> int:
        exchange, owner = self.world.exchange, machine.owner.id
        waiting = people.waiting_deals(exchange, owner)
        for each in waiting:
            people.approve(exchange, owner, people.approval_of(each))
        return len(waiting)

    def has(self, owner: PrincipalId, asset: str, account: str = "main") -> str:
        rows = assets.read_balances(self.world.exchange, owner)
        found = [
            row
            for row in rows
            if (row.asset.name, row.account) == (asset, account)
        ]
        return str(found[0].total) if found else "0"


@contextmanager
def open_market(folder: Path) -> Generator[Market]:
    # The owners in a trial answer at once.
    joining._ASK_EVERY = 0.02  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
    with PostgresContainer("postgres:18-alpine", driver="psycopg") as postgres:
        database = Database(postgres.get_connection_url(), connections=20)
        with _MIGRATING:
            migrate.migrate(database)
        exchange = Exchange(
            id=EXCHANGE,
            operator=OPERATOR_ID,
            key=PrivateKey.generate(),
            database=database,
            library=Library(
                TEMPLATES, {name: f"https://{name}.test" for name in SERVICES}
            ),
        )
        server_helpers.set_up(exchange)
        services = {name: FakeService(name) for name in SERVICES}
        stop = threading.Event()
        worker = threading.Thread(
            target=Worker(exchange, services, threads=2).run, args=(stop,)
        )
        worker.start()
        try:
            with (
                RunningServer(exchange) as server,
                httpx2.Client(base_url=server.url, timeout=30) as http,
            ):
                world = World(
                    exchange,
                    Clock(),
                    http,
                    server.provider,
                    server.login_provider,
                )
                yield Market(world, services, folder)
        finally:
            stop.set()
            worker.join()
        database.run(log.verify)
        database.close()
