"""Jobs name their service, change hands under a number, and wait while a deal is stuck."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    op.add_column("jobs", sa.Column("number", sa.BigInteger(), server_default="0", nullable=False))
    op.alter_column("jobs", "due_at", nullable=True)
    op.add_column("jobs", sa.Column("service", sa.String(collation="C"), nullable=True))
    # Until now nothing carried out jobs, so each one is still at its first call.
    op.execute(
        "UPDATE jobs SET service = contents.content::json #>> '{preview,calls,0,service}' "
        "FROM contents WHERE contents.transaction = jobs.transaction"
    )
    op.alter_column("jobs", "service", nullable=False)
