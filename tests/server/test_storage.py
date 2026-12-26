"""The tables, the permanent log and the published templates."""

from dataclasses import replace

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from tests.kit import PurchaseOrder
from tests.server.kit import Clock, Trader, World, make_exchange, ok
from transactor.protocol.ids import ServiceName
from transactor.server.library import Library
from transactor.server.operations import catalog, people
from transactor.server.storage import log
from transactor.server.storage.database import Database
from transactor.server.storage.tables import metadata


def test_the_migrations_create_exactly_our_tables(owner_url: str) -> None:
    engine = create_engine(owner_url)
    with engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"target_metadata": metadata})
        assert compare_metadata(context, metadata) == []
    engine.dispose()


@pytest.mark.parametrize(
    "command",
    [
        "UPDATE log SET entry = ''",
        "DELETE FROM log",
        "TRUNCATE log",
        "DELETE FROM transactions",
        "DROP TABLE log",
        "ALTER TABLE log DISABLE TRIGGER ALL",
    ],
)
def test_the_server_cannot_change_history(database: Database, command: str) -> None:
    with pytest.raises(ProgrammingError, match=r"permission denied|must be owner"):
        database.run(lambda connection: connection.execute(text(command)))


@pytest.mark.parametrize(
    "command",
    [
        "UPDATE log SET entry = replace(entry, 'principal-added', 'principal-adder')",
        "DELETE FROM log WHERE position = 3",
        "DELETE FROM log WHERE position = (SELECT max(position) FROM log)",
    ],
)
def test_changing_the_log_as_its_owner_is_noticed(
    database: Database, owner_url: str, command: str
) -> None:
    exchange = make_exchange(database, Clock())
    catalog.publish(exchange)
    people.add_principal(exchange, "operator", operator=True)
    assert database.run(log.verify).position == 7
    owner = Database(owner_url)
    owner.run(lambda connection: connection.execute(text(command)))
    owner.close()
    with pytest.raises(ValueError, match=r"log is"):
        database.run(log.verify)


def test_a_published_template_cannot_change(database: Database) -> None:
    exchange = make_exchange(database, Clock())
    assert len(catalog.publish(exchange)) == 6
    assert catalog.publish(exchange) == []
    # Another address counts as a change, because it decides where the calls go.
    moved = Library([PurchaseOrder()], {ServiceName("payments"): "https://elsewhere.test"})
    changed = replace(exchange, library=moved)
    with pytest.raises(catalog.CatalogError):
        catalog.publish(changed)
    with pytest.raises(catalog.CatalogError):
        catalog.check_installed(changed)


def test_ledger_movements_add_up(world: World, atlas: Trader, nova: Trader, owner_url: str) -> None:
    deal = world.accepted(atlas, nova)
    ok(atlas.commit(deal))
    owner = Database(owner_url)
    wrong = owner.run(
        lambda connection: connection.execute(
            text(
                "SELECT a.asset FROM assets a JOIN balances b USING (issuer, asset) "
                "GROUP BY a.issuer, a.asset, a.issued HAVING sum(b.total) <> a.issued"
            )
        ).all()
    )
    owner.close()
    assert wrong == []
