"""Every table. Only migrations change them in a running database."""

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    and_,
    false,
    not_,
    true,
)

from transactor.core.mandates import Mandate
from transactor.core.states import Direction, StepResult
from transactor.protocol.api import HandIn, JoinCode, RequestId
from transactor.protocol.canonical import Digest, Salt
from transactor.protocol.envelope import Content, Envelope, LinkKind, Suggestion
from transactor.protocol.ids import (
    AccountName,
    AgentId,
    AssetName,
    Currency,
    KeyId,
    MandateId,
    MessageId,
    PrincipalId,
    RoleName,
    ServiceName,
    TemplateName,
    TransactionId,
)
from transactor.protocol.keys import PublicKey, Token
from transactor.protocol.receipts import RecordedSignature
from transactor.server.storage.columns import Document, Exact, Moment, TextOf
from transactor.server.storage.deal_rules import DealRules

metadata = MetaData(
    naming_convention={
        "pk": "pk_%(table_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s",
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
    }
)

# Identity

principals = Table(
    "principals",
    metadata,
    Column("id", TextOf(PrincipalId), primary_key=True),
    Column("created_at", Moment, nullable=False),
)

agents = Table(
    "agents",
    metadata,
    Column("id", TextOf(AgentId), primary_key=True),
    Column(
        "principal",
        TextOf(PrincipalId),
        ForeignKey("principals.id"),
        nullable=False,
    ),
    Column("name", String, nullable=False),
    Column("listed", Boolean, nullable=False),
    # Why its open deals are being cancelled, until all of them are.
    Column("revoking", String),
    Column("created_at", Moment, nullable=False),
)

logins = Table(
    "logins",
    metadata,
    Column("subject", String, primary_key=True),
    Column("kind", String, nullable=False),
    Column(
        "principal",
        TextOf(PrincipalId),
        ForeignKey("principals.id"),
        nullable=False,
    ),
    Column("agent", TextOf(AgentId), ForeignKey("agents.id")),
    CheckConstraint("kind IN ('principal', 'agent', 'inventory')", name="kind"),
    CheckConstraint("(kind = 'agent') = (agent IS NOT NULL)", name="agent"),
)

joins = Table(
    "joins",
    metadata,
    # One for each login, so nobody can fill the table.
    Column("login", String, primary_key=True),
    Column("code", TextOf(JoinCode), nullable=False, unique=True),
    Column("key", Document[PublicKey](PublicKey)),
    Column("expires_at", Moment, nullable=False),
)

keys = Table(
    "keys",
    metadata,
    # The primary key makes a signing key belong to one agent forever.
    Column("id", TextOf(KeyId), primary_key=True),
    Column("agent", TextOf(AgentId), ForeignKey("agents.id"), nullable=False),
    Column("key", Document[PublicKey](PublicKey), nullable=False),
    Column("active", Boolean, nullable=False),
    Column("created_at", Moment, nullable=False),
)
Index(
    "one_active_key", keys.c.agent, unique=True, postgresql_where=keys.c.active
)

mandates = Table(
    "mandates",
    metadata,
    Column("id", TextOf(MandateId), primary_key=True),
    Column("agent", TextOf(AgentId), ForeignKey("agents.id"), nullable=False),
    Column("mandate", Document[Mandate](Mandate), nullable=False),
    Column("active", Boolean, nullable=False),
    Column("created_at", Moment, nullable=False),
)
Index(
    "one_active_mandate",
    mandates.c.agent,
    unique=True,
    postgresql_where=mandates.c.active,
)

approvals = Table(
    "approvals",
    metadata,
    Column("agent", TextOf(AgentId), ForeignKey("agents.id"), primary_key=True),
    Column("envelope", TextOf(Digest), primary_key=True),
    Column(
        "transaction",
        TextOf(TransactionId),
        ForeignKey("transactions.id"),
        nullable=False,
    ),
    Column("asked_at", Moment, nullable=False),
    Column("approved_at", Moment),
)

# Deals

templates = Table(
    "templates",
    metadata,
    Column("name", TextOf(TemplateName), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("hash", TextOf(Digest), nullable=False),
    Column("enabled", Boolean, nullable=False, server_default=true()),
    Column("published_at", Moment, nullable=False),
)

transactions = Table(
    "transactions",
    metadata,
    Column("id", TextOf(TransactionId), primary_key=True),
    Column("position", BigInteger, Identity(), nullable=False, unique=True),
    Column("state", String, nullable=False),
    Column("envelope", Document[Envelope](Envelope), nullable=False),
    Column("rules", Document[DealRules](DealRules), nullable=False),
    Column("public", Boolean, nullable=False),
    Column("template_name", TextOf(TemplateName), nullable=False),
    Column("template_version", Integer, nullable=False),
    Column("link_kind", Document[LinkKind](LinkKind)),
    Column("link_to", TextOf(TransactionId), ForeignKey("transactions.id")),
    Column("expires_at", Moment, nullable=False),
    Column("proposed", Boolean, nullable=False, server_default=false()),
    Column(
        "signatures",
        Document[tuple[RecordedSignature, ...]](tuple[RecordedSignature, ...]),
        nullable=False,
    ),
    Column("direction", Document[Direction](Direction)),
    Column("started_at", Moment),
    Column("settle_from", Moment),
    Column("reason", String),
    Column("ended_at", Moment),
    # From when its personal data can be erased. Empty if it has none, or can
    # always be refunded.
    Column("erase_from", Moment),
    ForeignKeyConstraint(
        ["template_name", "template_version"],
        ["templates.name", "templates.version"],
    ),
)
Index("transactions_by_link", transactions.c.link_to)
Index(
    "open_transactions",
    transactions.c.expires_at,
    postgresql_where=transactions.c.state.in_(
        ["draft", "proposed", "accepted"]
    ),
)

Index(
    "listings",
    transactions.c.position,
    postgresql_where=and_(
        transactions.c.public, transactions.c.state == "committed"
    ),
)
Index(
    "discarded_drafts",
    transactions.c.ended_at,
    postgresql_where=and_(
        transactions.c.state == "cancelled", not_(transactions.c.proposed)
    ),
)
Index(
    "running_transactions",
    transactions.c.state,
    postgresql_where=transactions.c.ended_at.is_(None),
)
Index(
    "transactions_to_erase",
    transactions.c.erase_from,
    postgresql_where=transactions.c.erase_from.is_not(None),
)

transaction_parties = Table(
    "transaction_parties",
    metadata,
    Column(
        "transaction",
        TextOf(TransactionId),
        ForeignKey("transactions.id"),
        primary_key=True,
    ),
    Column("agent", TextOf(AgentId), ForeignKey("agents.id"), primary_key=True),
    Column("role", TextOf(RoleName), nullable=False),
    Column("initiator", Boolean, nullable=False),
    Column("signed", Boolean, nullable=False, server_default=false()),
    # The log entry with the last thing that someone else did. Empty if there
    # was none.
    Column("news", BigInteger),
)
Index("transactions_by_agent", transaction_parties.c.agent)
Index("news_by_agent", transaction_parties.c.agent, transaction_parties.c.news)

contents = Table(
    "contents",
    metadata,
    Column(
        "transaction",
        TextOf(TransactionId),
        ForeignKey("transactions.id"),
        primary_key=True,
    ),
    Column("content", Document[Content](Content), nullable=False),
    Column(
        "results",
        Document[tuple[StepResult, ...]](tuple[StepResult, ...]),
        nullable=False,
    ),
    Column("results_salt", TextOf(Salt), nullable=False),
    Column("suggestion", Document[Suggestion](Suggestion)),
)

commitments = Table(
    "commitments",
    metadata,
    Column(
        "transaction",
        TextOf(TransactionId),
        ForeignKey("transactions.id"),
        primary_key=True,
    ),
    Column("agent", TextOf(AgentId), ForeignKey("agents.id"), primary_key=True),
    Column("currency", TextOf(Currency), primary_key=True),
    Column("amount", Exact, nullable=False),
    Column("signed_at", Moment, nullable=False),
    # False once the deal is cancelled or rolled back.
    Column("counts", Boolean, nullable=False),
)
Index("used_limits", commitments.c.agent, commitments.c.signed_at)

receipts = Table(
    "receipts",
    metadata,
    Column(
        "transaction",
        TextOf(TransactionId),
        ForeignKey("transactions.id"),
        primary_key=True,
    ),
    Column("token", TextOf(Token), nullable=False),
    # Kept with each receipt, because the exchange can change its key.
    Column("key", Document[PublicKey](PublicKey), nullable=False),
)

jobs = Table(
    "jobs",
    metadata,
    Column(
        "transaction",
        TextOf(TransactionId),
        ForeignKey("transactions.id"),
        primary_key=True,
    ),
    # The outside service that the next step needs.
    Column("service", TextOf(ServiceName), nullable=False),
    # A worker that takes the job moves this into the future. If the worker
    # dies, the job is simply due again. Empty while the deal is stuck.
    Column("due_at", Moment),
    # When the next answer should have come. A worker that only tries does not
    # change it.
    Column("waiting_since", Moment, nullable=False),
    # Goes up whenever the job changes hands, so a worker that froze can no
    # longer save.
    Column("number", BigInteger, nullable=False, server_default="0"),
)

# Messages

messages = Table(
    "messages",
    metadata,
    Column("id", TextOf(MessageId), primary_key=True),
    # Rises for each recipient in the order in which its messages were saved.
    Column("position", BigInteger, Identity(), nullable=False, unique=True),
    Column("sender", TextOf(AgentId), ForeignKey("agents.id"), nullable=False),
    Column(
        "recipient", TextOf(AgentId), ForeignKey("agents.id"), nullable=False
    ),
    Column("about", TextOf(TransactionId), ForeignKey("transactions.id")),
    Column("at", Moment, nullable=False),
    Column("size", Integer, nullable=False),
    Column("token", TextOf(Token), nullable=False),
    # Kept with each message, because agents can change their keys.
    Column("key", Document[PublicKey](PublicKey), nullable=False),
)
Index("messages_by_recipient", messages.c.recipient, messages.c.position)
Index("messages_by_sender", messages.c.sender, messages.c.position)
Index("messages_by_time", messages.c.at)
Index("messages_by_deal", messages.c.about)

message_files = Table(
    "message_files",
    metadata,
    Column(
        "message",
        TextOf(MessageId),
        ForeignKey("messages.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("number", Integer, primary_key=True),
    Column("content", LargeBinary, nullable=False),
)

# Ledger

balances = Table(
    "balances",
    metadata,
    Column("owner", String(collation="C"), primary_key=True),
    Column("account", TextOf(AccountName), primary_key=True),
    Column("issuer", TextOf(PrincipalId), primary_key=True),
    Column("asset", TextOf(AssetName), primary_key=True),
    Column("total", Exact, nullable=False),
    Column("held", Exact, nullable=False),
    CheckConstraint("held >= 0 AND held <= total", name="held"),
)

assets = Table(
    "assets",
    metadata,
    Column("issuer", TextOf(PrincipalId), primary_key=True),
    Column("asset", TextOf(AssetName), primary_key=True),
    Column("issued", Exact, nullable=False),
    CheckConstraint("issued >= 0", name="issued"),
)

movements = Table(
    "movements",
    metadata,
    Column("position", BigInteger, Identity(), primary_key=True),
    Column(
        "log_position", BigInteger, ForeignKey("log.position"), nullable=False
    ),
    Column("at", Moment, nullable=False),
    # Empty if units were issued or removed.
    Column("transaction", TextOf(TransactionId)),
    Column("changes", String, nullable=False),
    Column("salt", TextOf(Salt), nullable=False),
)
Index("movements_by_transaction", movements.c.transaction)

# The permanent log

log = Table(
    "log",
    metadata,
    Column("position", BigInteger, primary_key=True, autoincrement=False),
    Column("entry", String, nullable=False),
    Column("hash", TextOf(Digest), nullable=False, unique=True),
)

log_head = Table(
    "log_head",
    metadata,
    # One row. Locking it puts log entries in order.
    Column("one", Boolean, primary_key=True, server_default=true()),
    Column("position", BigInteger, nullable=False),
    Column("hash", TextOf(Digest), nullable=False),
    # Which database this is, as `recovery_mode.py` explains.
    Column("history", String, nullable=False),
    Column("recovering_from", Moment),
    CheckConstraint("one", name="one"),
)

# Recovery and erasure

erasures = Table(
    "erasures",
    metadata,
    # Can name a deal that a restored database does not know, so that it never
    # comes back.
    Column("transaction", TextOf(TransactionId), primary_key=True),
    Column("at", Moment, nullable=False),
)

handed_in = Table(
    "handed_in",
    metadata,
    # What agents still know about deals that a restored database may have lost.
    Column("transaction", TextOf(TransactionId), primary_key=True),
    Column("ended", Boolean, primary_key=True),
    Column("agent", TextOf(AgentId), primary_key=True),
    Column("item", Document[HandIn](HandIn), nullable=False),
    Column("at", Moment, nullable=False),
    # Why it could not be entered.
    Column("problem", String),
)

handovers = Table(
    "handovers",
    metadata,
    # Each receipt key signs the one after it.
    Column("position", BigInteger, Identity(), primary_key=True),
    Column("token", TextOf(Token), nullable=False),
)

requests = Table(
    "requests",
    metadata,
    # Whoever sent it, so two clients can pick the same request ID.
    Column("sender", String, primary_key=True),
    Column("request", TextOf(RequestId), primary_key=True),
    # Empty once the result was erased.
    Column("body", TextOf(Digest)),
    Column("result", String, nullable=False),
)
Index("requests_by_result", requests.c.result)
