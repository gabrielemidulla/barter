from collections.abc import Iterator
from itertools import count

import httpx2
import pytest
from sqlalchemy import create_engine, make_url, text
import structlog
from testcontainers.community.postgres import PostgresContainer

from tests.server import helpers
from tests.server.helpers import Clock, RunningServer, Trader, World
from transactor.server.storage import log, migrate
from transactor.server.storage.database import Database

_numbers = count()


@pytest.fixture(scope="session")
def postgres() -> Iterator[str]:
    """One Postgres for each test process.

    It has a migrated database to copy from.
    """
    structlog.configure(logger_factory=structlog.ReturnLoggerFactory())
    container = PostgresContainer(
        "postgres:18-alpine", driver="psycopg"
    ).with_command("postgres -c fsync=off -c max_connections=300")
    with container as running:
        url = running.get_connection_url()
        admin = create_engine(url, isolation_level="AUTOCOMMIT")
        with admin.connect() as connection:
            connection.execute(text("CREATE ROLE api LOGIN PASSWORD 'api'"))
            connection.execute(text("CREATE DATABASE ready"))
        owner = Database(_named(url, "ready"))
        migrate.migrate(owner, api_account="api")
        owner.close()
        admin.dispose()
        yield url


def _named(url: str, name: str) -> str:
    return (
        make_url(url).set(database=name).render_as_string(hide_password=False)
    )


@pytest.fixture
def owner_url(postgres: str) -> str:
    """A fresh database, as its owner sees it."""
    name = f"test_{next(_numbers)}"
    admin = create_engine(postgres, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {name} TEMPLATE ready"))
    admin.dispose()
    return _named(postgres, name)


@pytest.fixture
def database(owner_url: str) -> Iterator[Database]:
    """The same database, with the limited account that the server uses."""
    url = make_url(owner_url).set(username="api", password="api")  # noqa: S106
    database = Database(
        url.render_as_string(hide_password=False), connections=20
    )
    yield database
    database.close()


@pytest.fixture
def world(database: Database) -> Iterator[World]:
    clock = Clock()
    exchange = helpers.make_exchange(database, clock)
    helpers.set_up(exchange)
    with (
        RunningServer(exchange) as server,
        # After a crash the server closes its connection, so never use one
        # twice.
        httpx2.Client(
            base_url=server.url, timeout=30, headers={"Connection": "close"}
        ) as http,
    ):
        yield World(
            exchange, clock, http, server.provider, server.login_provider
        )
        database.run(log.verify)


@pytest.fixture
def atlas(world: World) -> Trader:
    """Buys parts. Has a budget of 5000 and 500 credits."""
    return world.buyer()


@pytest.fixture
def nova(world: World) -> Trader:
    """Sells parts. Has 100 sensors."""
    return world.seller()
