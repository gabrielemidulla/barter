"""The tables, the permanent log and the published templates."""

from dataclasses import replace
from datetime import timedelta

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from tests.helpers import PurchaseOrder
from tests.server import helpers
from tests.server.helpers import ADDRESSES, PAYMENTS, Clock, Trader, World
from transactor.protocol.ids import ServiceName
from transactor.server.operations import catalog, people
from transactor.server.storage import log, tables
from transactor.server.storage.database import Database, NoCopyError
from transactor.server.template_library import Library


def test_the_migrations_create_exactly_our_tables(owner_url: str) -> None:
    engine = create_engine(owner_url)
    with engine.connect() as connection:
        context = MigrationContext.configure(
            connection, opts={"target_metadata": tables.metadata}
        )
        assert compare_metadata(context, tables.metadata) == []
    engine.dispose()


@pytest.mark.parametrize(
    "command",
    [
        "UPDATE log SET entry = ''",
        "DELETE FROM log",
        "TRUNCATE log",
        "DELETE FROM receipts",
        "DROP TABLE log",
        "ALTER TABLE log DISABLE TRIGGER ALL",
    ],
)
def test_the_server_cannot_change_history(
    database: Database, command: str
) -> None:
    with pytest.raises(
        ProgrammingError, match=r"permission denied|must be owner"
    ):
        database.run(lambda connection: connection.execute(text(command)))


@pytest.mark.parametrize(
    "command",
    [
        (
            "UPDATE log SET entry = replace(entry, 'principal-added',"
            " 'principal-adder')"
        ),
        "DELETE FROM log WHERE position = 3",
        "DELETE FROM log WHERE position = (SELECT max(position) FROM log)",
    ],
)
def test_changing_the_log_as_its_owner_is_noticed(
    database: Database, owner_url: str, command: str
) -> None:
    exchange = helpers.make_exchange(database, Clock())
    catalog.publish(exchange)
    people.add_principal(exchange, "operator", operator=True)
    assert database.run(log.verify).position == 7
    owner = Database(owner_url)
    owner.run(lambda connection: connection.execute(text(command)))
    owner.close()
    with pytest.raises(ValueError, match=r"log is"):
        database.run(log.verify)


def test_a_published_template_cannot_change(database: Database) -> None:
    exchange = helpers.make_exchange(database, Clock())
    assert len(catalog.publish(exchange)) == 6
    assert catalog.publish(exchange) == []
    # Another address counts as a change, because it decides where the calls go.
    moved = Library(
        [PurchaseOrder()], ADDRESSES | {PAYMENTS: "https://elsewhere.test"}
    )
    changed = replace(exchange, library=moved)
    with pytest.raises(catalog.CatalogError):
        catalog.publish(changed)
    with pytest.raises(catalog.CatalogError):
        catalog.check_installed(changed)
    # An address that the template never calls does not matter.
    more = Library(
        [PurchaseOrder()],
        ADDRESSES | {ServiceName("mail"): "https://mail.test"},
    )
    catalog.check_installed(replace(exchange, library=more))


def test_a_template_needs_its_services(database: Database) -> None:
    exchange = replace(
        helpers.make_exchange(database, Clock()),
        library=Library([PurchaseOrder()], {}),
    )
    with pytest.raises(catalog.CatalogError, match="payments, fulfilment"):
        catalog.publish(exchange)


def test_built_in_templates_are_found_as_plugins() -> None:
    library = Library.from_plugins(["purchase-order", "refund"], ADDRESSES)
    assert [installed.template.name for installed in library] == [
        "purchase-order",
        "refund",
    ]
    with pytest.raises(ValueError, match="barter"):
        Library.from_plugins(["barter"], ADDRESSES)


def test_ledger_movements_add_up(
    world: World, atlas: Trader, nova: Trader, owner_url: str
) -> None:
    deal = world.accepted(atlas, nova)
    helpers.ok(atlas.commit(deal))
    owner = Database(owner_url)
    wrong = owner.run(
        lambda connection: connection.execute(
            text(
                "SELECT a.asset FROM assets a JOIN balances b USING (issuer,"
                " asset) GROUP BY a.issuer, a.asset, a.issued HAVING"
                " sum(b.total) <> a.issued"
            )
        ).all()
    )
    owner.close()
    assert wrong == []


def test_a_database_error_does_not_show_what_was_saved(
    database: Database,
) -> None:
    query = text("SELECT CAST(:value AS integer) FROM nowhere")
    with pytest.raises(ProgrammingError) as error:
        database.run(
            lambda connection: connection.execute(query, {"value": "a secret"})
        )
    assert "a secret" not in str(error.value)


def test_a_second_copy_that_is_demanded_must_exist(owner_url: str) -> None:
    demanding = Database(owner_url, needs_copy=True)
    with pytest.raises(NoCopyError):
        demanding.wait_for_copy()
    assert not demanding.is_copied(timedelta(seconds=1))
    demanding.close()
