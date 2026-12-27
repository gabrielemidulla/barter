"""Creates and updates the tables, and limits what the API's account can do to them."""

from importlib.resources import files

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, text

from transactor.server.storage.database import Database
from transactor.server.storage.tables import metadata

_NEVER_CHANGED = {"log"}
# The end of a deal is safe although deals are in this list, because its receipt refers to it.
_DELETABLE = {
    "approvals", "commitments", "contents", "handed_in", "jobs", "joins", "logins", "mandates",
    "message_files", "messages", "movements", "requests", "transaction_parties", "transactions",
}  # fmt: skip


def migrate(database: Database, api_account: str | None = None) -> None:
    config = Config()
    config.set_main_option(
        "script_location", str(files("transactor.server.storage") / "migrations")
    )
    with database.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        if api_account is not None:
            _limit(connection, api_account)


def _limit(connection: Connection, account: str) -> None:
    """Even a mistake in the API can then never change the permanent log."""
    name = connection.dialect.identifier_preparer.quote_identifier(account)
    for table in metadata.tables:
        allowed = ["SELECT", "INSERT"]
        if table not in _NEVER_CHANGED:
            allowed.append("UPDATE")
        if table in _DELETABLE:
            allowed.append("DELETE")
        connection.execute(text(f"REVOKE ALL ON {table} FROM {name}"))
        connection.execute(text(f"GRANT {', '.join(allowed)} ON {table} TO {name}"))
