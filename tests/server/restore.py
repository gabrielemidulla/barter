"""Backs up the test database, and restores it.

The backup is put in its place as a restore would.
"""

from dataclasses import dataclass
from itertools import count

from sqlalchemy import create_engine, make_url, text

from transactor.server.storage.database import Database

_numbers = count()


@dataclass
class Backup:
    database: Database
    owner_url: str
    name: str = ""

    @classmethod
    def take(cls, database: Database, owner_url: str) -> "Backup":
        backup = cls(database, owner_url)
        backup.name = backup._copy(make_url(owner_url).database or "")
        return backup

    def restore(self, *, noticed: bool = True) -> None:
        """The server goes on with the old data.

        `noticed`: Postgres shows that it is another.
        """
        name = self._copy(self.name)
        if noticed:
            owner = create_engine(make_url(self.owner_url).set(database=name))
            with owner.begin() as connection:
                connection.execute(
                    text("UPDATE log_head SET history = 'before the restore'")
                )
            owner.dispose()
        url = make_url(self.owner_url).set(
            database=name,
            username="api",
            password="api",  # noqa: S106 - test only
        )
        self.database.engine.dispose()
        self.database.engine = Database(
            url.render_as_string(hide_password=False)
        ).engine

    def _copy(self, source: str) -> str:
        """Postgres copies a database only while nobody uses it."""
        self.database.engine.dispose()
        name = f"copy_{make_url(self.owner_url).database}_{next(_numbers)}"
        admin = create_engine(
            make_url(self.owner_url).set(database="postgres"),
            isolation_level="AUTOCOMMIT",
        )
        with admin.connect() as connection:
            connection.execute(
                text(f"CREATE DATABASE {name} TEMPLATE {source}")
            )
        admin.dispose()
        return name
