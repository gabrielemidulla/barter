"""What recovery and erasure need."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"

_HISTORY = (
    "(SELECT system_identifier FROM pg_control_system()) || '/' || "
    "left(pg_walfile_name(pg_current_wal_lsn()), 8)"
)


def upgrade() -> None:
    op.add_column("log_head", sa.Column("history", sa.String(), nullable=True))
    op.execute(f"UPDATE log_head SET history = {_HISTORY}")  # noqa: S608
    op.alter_column("log_head", "history", nullable=False)
    op.add_column("log_head", sa.Column("recovering_from", sa.DateTime(timezone=True)))

    op.add_column("movements", sa.Column("transaction", sa.String(collation="C")))
    op.execute(
        "UPDATE movements SET transaction = log.entry::json #>> '{body,transaction}' "
        "FROM log WHERE log.position = movements.log_position"
    )
    op.create_index("movements_by_transaction", "movements", ["transaction"])

    op.add_column("transactions", sa.Column("erase_from", sa.DateTime(timezone=True)))
    op.create_index(
        "transactions_to_erase",
        "transactions",
        ["erase_from"],
        postgresql_where=sa.text("erase_from IS NOT NULL"),
    )
    op.create_index(
        "running_transactions",
        "transactions",
        ["state"],
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_table(
        "erasures",
        sa.Column("transaction", sa.String(collation="C"), primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "handed_in",
        sa.Column("transaction", sa.String(collation="C"), primary_key=True),
        sa.Column("ended", sa.Boolean(), primary_key=True),
        sa.Column("agent", sa.String(collation="C"), primary_key=True),
        sa.Column("item", sa.Text(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("problem", sa.String()),
    )
    op.create_table(
        "handovers",
        sa.Column("position", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("token", sa.String(collation="C"), nullable=False),
    )
