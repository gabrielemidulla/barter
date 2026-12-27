"""What travels between a client and the exchange."""

import re
from typing import Literal

from pydantic import Field, JsonValue, model_validator

from transactor.protocol.amounts import Amount, Money
from transactor.protocol.canonical import Digest, Salt, salted_digest
from transactor.protocol.envelope import Content, Envelope, Link, LinkKind, Suggestion
from transactor.protocol.ids import (
    AccountName,
    AgentId,
    AssetName,
    ExchangeId,
    KeyId,
    Name,
    PrincipalId,
    RoleName,
    ServiceName,
    TemplateName,
    TransactionId,
)
from transactor.protocol.keys import PublicKey, Token
from transactor.protocol.messages import MOST_FILES, Base64
from transactor.protocol.receipts import RecordedSignature
from transactor.protocol.struct import Struct, Timestamp
from transactor.protocol.text import Text


class RequestId(Text):
    """Chosen by the client. Sending the same one again returns the first result."""

    pattern = re.compile(r"[0-9A-Za-z_-]{1,64}")


class Label(Text):
    """A short readable text on one line."""

    pattern = re.compile(r"[^\x00-\x1f\x7f-\x9f]{1,200}")


type StateName = Literal[
    "draft",
    "proposed",
    "accepted",
    "committing",
    "stuck",
    "committed",
    "cancelled",
    "rolled-back",
]


class JoinCode(Text):
    """Shown on both sides, so a person can compare it."""

    pattern = re.compile(r"[a-z2-7]{16}")


class ProblemReport(Struct):
    """An error, in the format of RFC 9457."""

    type: Literal["about:blank"] = "about:blank"
    status: int
    title: str
    problem: str
    """A fixed code, such as `mandate-does-not-allow-it`."""


class LoginInfo(Struct):
    """Where agents get their access tokens. Everything else is in the provider's own metadata."""

    issuer: str
    audience: str


class ExchangeInfo(Struct):
    id: ExchangeId
    operator: PrincipalId
    key: PublicKey
    """Signs the receipts."""
    handovers: tuple[Token, ...] = ()
    """How this key follows from the earlier ones."""
    login: LoginInfo
    recovering_from: Timestamp | None = None
    """Only after a restore from a backup: agents should hand in what ended since then."""
    recovery: Digest | None = None
    """Another one for every restore, so that agents know when to hand in everything again."""


class TemplateInfo(Struct):
    name: TemplateName
    version: int
    hash: Digest
    about: str
    """What it is for, in a few sentences."""
    roles: tuple[RoleName, ...]
    """The initiator comes first."""
    public: bool
    continues: LinkKind | None = None
    """It needs this link to an earlier deal."""
    expires_after_seconds: int
    """Unless the initiator says something else."""
    reversed_by: TemplateName | None = None
    """The kind of deal that gives everything back."""
    terms: dict[str, JsonValue]
    """A JSON Schema."""


class AgentInfo(Struct):
    id: AgentId
    principal: PrincipalId
    name: str


class BalanceInfo(Struct):
    account: AccountName
    issuer: PrincipalId
    asset: AssetName
    total: Amount
    held: Amount


class CreateTransaction(Struct):
    request: RequestId
    template: TemplateName
    version: int | None = Field(default=None, ge=1, le=1_000_000)
    """The newest version, unless given."""
    terms: dict[str, JsonValue]
    others: dict[RoleName, AgentId] = Field(max_length=20)
    """Who takes each role. The sender is the initiator."""
    expires_after_seconds: int | None = Field(default=None, ge=1, le=315_360_000)
    link: Link | None = None


class SignTransaction(Struct):
    """The signed statement says which step this is: propose, accept, reject..."""

    token: Token
    suggestion: Suggestion | None = None


class StepInfo(Struct):
    """How a call to an outside service ended, or taking it back."""

    service: ServiceName
    operation: Name
    undo: bool
    done: bool
    reference: str | None = None
    """What the service calls it, such as a payment ID."""
    reason: str | None = None
    """Why it failed, in the words of the service."""


class EscrowInfo(Struct):
    issuer: PrincipalId
    asset: AssetName
    quantity: Amount


class TransactionInfo(Struct):
    id: TransactionId
    state: StateName
    envelope: Envelope
    content: Content
    signatures: tuple[RecordedSignature, ...]
    reason: str | None = None
    suggestion: Suggestion | None = None
    waiting_for_approval: bool = False
    approved: bool = False
    """The owner of the agent that asks has approved it. The agent can now sign."""
    steps: tuple[StepInfo, ...] = ()
    """In the order in which they ended. Only its parties see them."""
    in_escrow: tuple[EscrowInfo, ...] = ()
    """What this deal still keeps in escrow. Only its parties see it."""


class TransactionList(Struct):
    items: tuple[TransactionInfo, ...]
    next: int | None = None
    """Send this as `after` to read on."""


class SendMessage(Struct):
    token: Token
    """The signed message. It names its files and their hashes."""
    files: tuple[Base64, ...] = Field(default=(), max_length=MOST_FILES)
    """What is in them, in the same order."""


class MessageInfo(Struct):
    """Everything about the message itself is in the token."""

    token: Token
    key: PublicKey
    """The sender's key at that time. That it is the sender's, only the exchange can say."""
    sender_principal: PrincipalId


class WholeMessage(Struct):
    info: MessageInfo
    files: tuple[Base64, ...]
    """In the order in which the message names them."""


class MessageList(Struct):
    """Oldest first."""

    items: tuple[MessageInfo, ...]
    earlier: int | None = None
    """Send this as `before` to read what came before."""


class NewsMark(Text):
    """How far an agent has read. Only the exchange knows what is in it."""

    pattern = re.compile(r"[0-9a-f]{16}\.[0-9]{1,18}\.[0-9]{1,18}")


class News(Struct):
    """What others did since an agent last asked."""

    deals: tuple[TransactionInfo, ...]
    """As they are now, even if more than one thing happened to them."""
    messages: tuple[MessageInfo, ...]
    more: bool
    """There is more. Ask again at once."""
    mark: NewsMark
    """Send this as `after` next time."""


class ReceiptInfo(Struct):
    token: Token
    content: Content
    key: PublicKey


class RequestJoin(Struct):
    """Sent by a login that belongs to nobody yet. An agent sends its key, a stock system none."""

    key: PublicKey | None = None
    proof: Token | None = None
    """A key claim signed by the key itself."""


class JoinInfo(Struct):
    """The principal compares this with what the agent's side shows, then approves the code."""

    code: JoinCode
    key: KeyId | None
    expires_at: Timestamp


class ReplaceKey(Struct):
    key: PublicKey
    proof: Token
    approval: Token
    """The same claim signed by the old key."""


class MandateInfo(Struct):
    hash: Digest
    """An agent names this in the statements it signs."""
    mandate: dict[str, JsonValue]
    used: tuple[Money, ...]
    """What the agent has signed in the period that runs now. The mandate limits this."""
    period_ends: Timestamp

    def is_genuine(self) -> bool:
        """Whether the hash belongs to this mandate."""
        content = {name: value for name, value in self.mandate.items() if name != "salt"}
        try:
            return self.hash == mandate_hash(content, Salt(str(self.mandate["salt"])))
        except (KeyError, ValueError):
            return False


def mandate_hash(content: dict[str, JsonValue], salt: Salt) -> Digest:
    return salted_digest("transactor.mandate.v1", content, salt)


class ApproveTransaction(Struct):
    transaction: TransactionId
    agent: AgentId
    envelope: Digest


class ChangeAsset(Struct):
    request: RequestId
    change: Literal["issue", "remove"]
    asset: AssetName
    quantity: Amount
    account: AccountName
    owner: PrincipalId | None = None
    """Who receives new units. The issuer itself, unless the operator names someone else."""


class KeyInfo(Struct):
    id: KeyId


class HandIn(Struct):
    """What an agent still knows about a deal, after the exchange was restored from a backup."""

    receipt: ReceiptInfo | None = None
    """If the deal ended."""
    unfinished: TransactionInfo | None = None
    """If the agent signed it and never heard how it ended."""

    @model_validator(mode="after")
    def _check(self) -> "HandIn":
        if (self.receipt is None) == (self.unfinished is None):
            raise ValueError("hand in either a receipt or an unfinished deal")
        return self
