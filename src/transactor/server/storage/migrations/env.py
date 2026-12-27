"""Alembic runs this. The connection always comes from `migrate`."""

from alembic import context

from transactor.server.storage import tables

context.configure(
    connection=context.config.attributes["connection"],
    target_metadata=tables.metadata,
)
with context.begin_transaction():
    context.run_migrations()
