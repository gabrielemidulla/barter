"""All tables."""

from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None

_START = "faea4670d3d690c732fc575a5959e09960929e8f4019ef116a65a960f3d72fd2"
_HISTORY = (
    "(SELECT system_identifier FROM pg_control_system()) || '/' || "
    "left(pg_walfile_name(pg_current_wal_lsn()), 8)"
)


def upgrade() -> None:
    """Create every table and the first row of the log's end."""
    op.create_table(
        "assets",
        sa.Column("issuer", sa.String(collation="C"), nullable=False),
        sa.Column("asset", sa.String(collation="C"), nullable=False),
        sa.Column("issued", sa.Numeric(), nullable=False),
        sa.CheckConstraint("issued >= 0", name=op.f("ck_assets_issued")),
        sa.PrimaryKeyConstraint("issuer", "asset", name=op.f("pk_assets")),
    )
    op.create_table(
        "balances",
        sa.Column("owner", sa.String(collation="C"), nullable=False),
        sa.Column("account", sa.String(collation="C"), nullable=False),
        sa.Column("issuer", sa.String(collation="C"), nullable=False),
        sa.Column("asset", sa.String(collation="C"), nullable=False),
        sa.Column("total", sa.Numeric(), nullable=False),
        sa.Column("held", sa.Numeric(), nullable=False),
        sa.CheckConstraint(
            "held >= 0 AND held <= total", name=op.f("ck_balances_held")
        ),
        sa.PrimaryKeyConstraint(
            "owner", "account", "issuer", "asset", name=op.f("pk_balances")
        ),
    )
    op.create_table(
        "erasures",
        sa.Column("transaction", sa.String(collation="C"), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("transaction", name=op.f("pk_erasures")),
    )
    op.create_table(
        "handed_in",
        sa.Column("transaction", sa.String(collation="C"), nullable=False),
        sa.Column("ended", sa.Boolean(), nullable=False),
        sa.Column("agent", sa.String(collation="C"), nullable=False),
        sa.Column("item", sa.Text(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("problem", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint(
            "transaction", "ended", "agent", name=op.f("pk_handed_in")
        ),
    )
    op.create_table(
        "handovers",
        sa.Column(
            "position",
            sa.BigInteger(),
            sa.Identity(always=False),
            nullable=False,
        ),
        sa.Column("token", sa.String(collation="C"), nullable=False),
        sa.PrimaryKeyConstraint("position", name=op.f("pk_handovers")),
    )
    op.create_table(
        "joins",
        sa.Column("login", sa.String(), nullable=False),
        sa.Column("code", sa.String(collation="C"), nullable=False),
        sa.Column("key", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("login", name=op.f("pk_joins")),
        sa.UniqueConstraint("code", name=op.f("uq_joins_code")),
    )
    op.create_table(
        "log",
        sa.Column(
            "position", sa.BigInteger(), autoincrement=False, nullable=False
        ),
        sa.Column("entry", sa.String(), nullable=False),
        sa.Column("hash", sa.String(collation="C"), nullable=False),
        sa.PrimaryKeyConstraint("position", name=op.f("pk_log")),
        sa.UniqueConstraint("hash", name=op.f("uq_log_hash")),
    )
    op.create_table(
        "log_head",
        sa.Column(
            "one", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
        sa.Column("position", sa.BigInteger(), nullable=False),
        sa.Column("hash", sa.String(collation="C"), nullable=False),
        sa.Column("history", sa.String(), nullable=False),
        sa.Column("recovering_from", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("one", name=op.f("ck_log_head_one")),
        sa.PrimaryKeyConstraint("one", name=op.f("pk_log_head")),
    )
    op.create_table(
        "principals",
        sa.Column("id", sa.String(collation="C"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_principals")),
    )
    op.create_table(
        "requests",
        sa.Column("sender", sa.String(), nullable=False),
        sa.Column("request", sa.String(collation="C"), nullable=False),
        sa.Column("body", sa.String(collation="C"), nullable=True),
        sa.Column("result", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("sender", "request", name=op.f("pk_requests")),
    )
    op.create_index("requests_by_result", "requests", ["result"], unique=False)
    op.create_table(
        "templates",
        sa.Column("name", sa.String(collation="C"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("hash", sa.String(collation="C"), nullable=False),
        sa.Column(
            "enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("name", "version", name=op.f("pk_templates")),
    )
    op.create_table(
        "agents",
        sa.Column("id", sa.String(collation="C"), nullable=False),
        sa.Column("principal", sa.String(collation="C"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("listed", sa.Boolean(), nullable=False),
        sa.Column("revoking", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["principal"], ["principals.id"], name=op.f("fk_agents_principal")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agents")),
    )
    op.create_table(
        "movements",
        sa.Column(
            "position",
            sa.BigInteger(),
            sa.Identity(always=False),
            nullable=False,
        ),
        sa.Column("log_position", sa.BigInteger(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("transaction", sa.String(collation="C"), nullable=True),
        sa.Column("changes", sa.String(), nullable=False),
        sa.Column("salt", sa.String(collation="C"), nullable=False),
        sa.ForeignKeyConstraint(
            ["log_position"],
            ["log.position"],
            name=op.f("fk_movements_log_position"),
        ),
        sa.PrimaryKeyConstraint("position", name=op.f("pk_movements")),
    )
    op.create_index(
        "movements_by_transaction", "movements", ["transaction"], unique=False
    )
    op.create_table(
        "transactions",
        sa.Column("id", sa.String(collation="C"), nullable=False),
        sa.Column(
            "position",
            sa.BigInteger(),
            sa.Identity(always=False),
            nullable=False,
        ),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("envelope", sa.Text(), nullable=False),
        sa.Column("rules", sa.Text(), nullable=False),
        sa.Column("public", sa.Boolean(), nullable=False),
        sa.Column("template_name", sa.String(collation="C"), nullable=False),
        sa.Column("template_version", sa.Integer(), nullable=False),
        sa.Column("link_kind", sa.Text(), nullable=True),
        sa.Column("link_to", sa.String(collation="C"), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "proposed",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("signatures", sa.Text(), nullable=False),
        sa.Column("direction", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settle_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("erase_from", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["link_to"],
            ["transactions.id"],
            name=op.f("fk_transactions_link_to"),
        ),
        sa.ForeignKeyConstraint(
            ["template_name", "template_version"],
            ["templates.name", "templates.version"],
            name=op.f("fk_transactions_template_name"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_transactions")),
        sa.UniqueConstraint("position", name=op.f("uq_transactions_position")),
    )
    op.create_index(
        "discarded_drafts",
        "transactions",
        ["ended_at"],
        unique=False,
        postgresql_where=sa.text("state = 'cancelled' AND NOT proposed"),
    )
    op.create_index(
        "listings",
        "transactions",
        ["position"],
        unique=False,
        postgresql_where=sa.text("public AND state = 'committed'"),
    )
    op.create_index(
        "open_transactions",
        "transactions",
        ["expires_at"],
        unique=False,
        postgresql_where=sa.text("state IN ('draft', 'proposed', 'accepted')"),
    )
    op.create_index(
        "running_transactions",
        "transactions",
        ["state"],
        unique=False,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_index(
        "transactions_by_link", "transactions", ["link_to"], unique=False
    )
    op.create_index(
        "transactions_to_erase",
        "transactions",
        ["erase_from"],
        unique=False,
        postgresql_where=sa.text("erase_from IS NOT NULL"),
    )
    op.create_table(
        "approvals",
        sa.Column("agent", sa.String(collation="C"), nullable=False),
        sa.Column("envelope", sa.String(collation="C"), nullable=False),
        sa.Column("transaction", sa.String(collation="C"), nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["agent"], ["agents.id"], name=op.f("fk_approvals_agent")
        ),
        sa.ForeignKeyConstraint(
            ["transaction"],
            ["transactions.id"],
            name=op.f("fk_approvals_transaction"),
        ),
        sa.PrimaryKeyConstraint("agent", "envelope", name=op.f("pk_approvals")),
    )
    op.create_table(
        "commitments",
        sa.Column("transaction", sa.String(collation="C"), nullable=False),
        sa.Column("agent", sa.String(collation="C"), nullable=False),
        sa.Column("currency", sa.String(collation="C"), nullable=False),
        sa.Column("amount", sa.Numeric(), nullable=False),
        sa.Column("signed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("counts", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["agent"], ["agents.id"], name=op.f("fk_commitments_agent")
        ),
        sa.ForeignKeyConstraint(
            ["transaction"],
            ["transactions.id"],
            name=op.f("fk_commitments_transaction"),
        ),
        sa.PrimaryKeyConstraint(
            "transaction", "agent", "currency", name=op.f("pk_commitments")
        ),
    )
    op.create_index(
        "used_limits", "commitments", ["agent", "signed_at"], unique=False
    )
    op.create_table(
        "contents",
        sa.Column("transaction", sa.String(collation="C"), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("results", sa.Text(), nullable=False),
        sa.Column("results_salt", sa.String(collation="C"), nullable=False),
        sa.Column("suggestion", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["transaction"],
            ["transactions.id"],
            name=op.f("fk_contents_transaction"),
        ),
        sa.PrimaryKeyConstraint("transaction", name=op.f("pk_contents")),
    )
    op.create_table(
        "jobs",
        sa.Column("transaction", sa.String(collation="C"), nullable=False),
        sa.Column("service", sa.String(collation="C"), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("waiting_since", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "number", sa.BigInteger(), server_default="0", nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["transaction"],
            ["transactions.id"],
            name=op.f("fk_jobs_transaction"),
        ),
        sa.PrimaryKeyConstraint("transaction", name=op.f("pk_jobs")),
    )
    op.create_table(
        "keys",
        sa.Column("id", sa.String(collation="C"), nullable=False),
        sa.Column("agent", sa.String(collation="C"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["agent"], ["agents.id"], name=op.f("fk_keys_agent")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_keys")),
    )
    op.create_index(
        "one_active_key",
        "keys",
        ["agent"],
        unique=True,
        postgresql_where=sa.text("active"),
    )
    op.create_table(
        "logins",
        sa.Column("subject", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("principal", sa.String(collation="C"), nullable=False),
        sa.Column("agent", sa.String(collation="C"), nullable=True),
        sa.CheckConstraint(
            "(kind = 'agent') = (agent IS NOT NULL)",
            name=op.f("ck_logins_agent"),
        ),
        sa.CheckConstraint(
            "kind IN ('principal', 'agent', 'inventory')",
            name=op.f("ck_logins_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["agent"], ["agents.id"], name=op.f("fk_logins_agent")
        ),
        sa.ForeignKeyConstraint(
            ["principal"], ["principals.id"], name=op.f("fk_logins_principal")
        ),
        sa.PrimaryKeyConstraint("subject", name=op.f("pk_logins")),
    )
    op.create_table(
        "mandates",
        sa.Column("id", sa.String(collation="C"), nullable=False),
        sa.Column("agent", sa.String(collation="C"), nullable=False),
        sa.Column("mandate", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["agent"], ["agents.id"], name=op.f("fk_mandates_agent")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mandates")),
    )
    op.create_index(
        "one_active_mandate",
        "mandates",
        ["agent"],
        unique=True,
        postgresql_where=sa.text("active"),
    )
    op.create_table(
        "messages",
        sa.Column("id", sa.String(collation="C"), nullable=False),
        sa.Column(
            "position",
            sa.BigInteger(),
            sa.Identity(always=False),
            nullable=False,
        ),
        sa.Column("sender", sa.String(collation="C"), nullable=False),
        sa.Column("recipient", sa.String(collation="C"), nullable=False),
        sa.Column("about", sa.String(collation="C"), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("token", sa.String(collation="C"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["about"], ["transactions.id"], name=op.f("fk_messages_about")
        ),
        sa.ForeignKeyConstraint(
            ["recipient"], ["agents.id"], name=op.f("fk_messages_recipient")
        ),
        sa.ForeignKeyConstraint(
            ["sender"], ["agents.id"], name=op.f("fk_messages_sender")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_messages")),
        sa.UniqueConstraint("position", name=op.f("uq_messages_position")),
    )
    op.create_index("messages_by_deal", "messages", ["about"], unique=False)
    op.create_index(
        "messages_by_recipient",
        "messages",
        ["recipient", "position"],
        unique=False,
    )
    op.create_index(
        "messages_by_sender", "messages", ["sender", "position"], unique=False
    )
    op.create_index("messages_by_time", "messages", ["at"], unique=False)
    op.create_table(
        "receipts",
        sa.Column("transaction", sa.String(collation="C"), nullable=False),
        sa.Column("token", sa.String(collation="C"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["transaction"],
            ["transactions.id"],
            name=op.f("fk_receipts_transaction"),
        ),
        sa.PrimaryKeyConstraint("transaction", name=op.f("pk_receipts")),
    )
    op.create_table(
        "transaction_parties",
        sa.Column("transaction", sa.String(collation="C"), nullable=False),
        sa.Column("agent", sa.String(collation="C"), nullable=False),
        sa.Column("role", sa.String(collation="C"), nullable=False),
        sa.Column("initiator", sa.Boolean(), nullable=False),
        sa.Column(
            "signed",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("news", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(
            ["agent"], ["agents.id"], name=op.f("fk_transaction_parties_agent")
        ),
        sa.ForeignKeyConstraint(
            ["transaction"],
            ["transactions.id"],
            name=op.f("fk_transaction_parties_transaction"),
        ),
        sa.PrimaryKeyConstraint(
            "transaction", "agent", name=op.f("pk_transaction_parties")
        ),
    )
    op.create_index(
        "news_by_agent", "transaction_parties", ["agent", "news"], unique=False
    )
    op.create_index(
        "transactions_by_agent", "transaction_parties", ["agent"], unique=False
    )
    op.create_table(
        "message_files",
        sa.Column("message", sa.String(collation="C"), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(
            ["message"],
            ["messages.id"],
            name=op.f("fk_message_files_message"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "message", "number", name=op.f("pk_message_files")
        ),
    )
    op.execute(
        "INSERT INTO log_head (position, hash, history) "  # noqa: S608
        f"VALUES (0, '{_START}', {_HISTORY})"
    )
