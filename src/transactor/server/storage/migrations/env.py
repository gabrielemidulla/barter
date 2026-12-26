"""Alembic runs this. The connection always comes from `migrate`."""

from alembic import context

from transactor.server.storage.tables import metadata

context.configure(connection=context.config.attributes["connection"], target_metadata=metadata)
with context.begin_transaction():
    context.run_migrations()
