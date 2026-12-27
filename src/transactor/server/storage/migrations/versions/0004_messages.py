"""Messages with files, and what is new for each agent."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    op.add_column("transaction_parties", sa.Column("news", sa.BigInteger()))
    op.create_index("news_by_agent", "transaction_parties", ["agent", "news"])
    # Whoever asks for the first time then also hears about the deals that are open now.
    op.execute(
        "UPDATE transaction_parties SET news = 0 FROM transactions "
        "WHERE transactions.id = transaction_parties.transaction "
        "AND transactions.proposed AND transactions.ended_at IS NULL"
    )

    op.create_table(
        "messages",
        sa.Column("id", sa.String(collation="C"), primary_key=True),
        sa.Column("position", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("sender", sa.String(collation="C"), nullable=False),
        sa.Column("recipient", sa.String(collation="C"), nullable=False),
        sa.Column("about", sa.String(collation="C")),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("token", sa.String(collation="C"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.UniqueConstraint("position", name="uq_messages_position"),
        sa.ForeignKeyConstraint(["sender"], ["agents.id"], name="fk_messages_sender"),
        sa.ForeignKeyConstraint(["recipient"], ["agents.id"], name="fk_messages_recipient"),
        sa.ForeignKeyConstraint(["about"], ["transactions.id"], name="fk_messages_about"),
    )
    op.create_index("messages_by_recipient", "messages", ["recipient", "position"])
    op.create_index("messages_by_sender", "messages", ["sender", "position"])
    op.create_index("messages_by_time", "messages", ["at"])
    op.create_index("messages_by_deal", "messages", ["about"])
    op.create_table(
        "message_files",
        sa.Column("message", sa.String(collation="C"), primary_key=True),
        sa.Column("number", sa.Integer(), primary_key=True),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(
            ["message"], ["messages.id"], name="fk_message_files_message", ondelete="CASCADE"
        ),
    )
