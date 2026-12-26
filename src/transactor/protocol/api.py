"""What travels between a client and the exchange."""

import re
from typing import Literal

from pydantic import Field, JsonValue

from transactor.protocol.amounts import Amount
from transactor.protocol.canonical import Digest
from transactor.protocol.envelope import Content, Envelope, Link, Suggestion
from transactor.protocol.ids import (
    AccountName,
    AgentId,
    AssetName,
    ExchangeId,
    KeyId,
    PrincipalId,
    RoleName,
    TemplateName,
    TransactionId,
)
from transactor.protocol.keys import PublicKey, Token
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


class ExchangeInfo(Struct):
    id: ExchangeId
    operator: PrincipalId
    key: PublicKey
    """Signs the receipts."""


class TemplateInfo(Struct):
    name: TemplateName
    version: int
    hash: Digest
    roles: tuple[RoleName, ...]
    public: bool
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


class TransactionInfo(Struct):
    id: TransactionId
    state: StateName
    envelope: Envelope
    content: Content
    signatures: tuple[RecordedSignature, ...]
    reason: str | None = None
    suggestion: Suggestion | None = None
    waiting_for_approval: bool = False


class TransactionList(Struct):
    items: tuple[TransactionInfo, ...]
    next: int | None = None
    """Send this as `after` to read on."""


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


class RegisterAgent(Struct):
    code: JoinCode
    name: Label
    listed: bool = False


class ReplaceKey(Struct):
    key: PublicKey
    proof: Token
    approval: Token | None = None
    """The same claim signed by the old key. A principal replacing a lost key leaves it out."""


class GiveMandate(Struct):
    """The exchange adds the mandate's ID, agent, principal and random value."""

    mandate: dict[str, JsonValue]


class MandateInfo(Struct):
    hash: Digest
    """An agent names this in the statements it signs."""
    mandate: dict[str, JsonValue]


class WaitingApproval(Struct):
    agent: AgentId
    transaction: TransactionInfo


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


class AddInventoryLogin(Struct):
    """A login that can change this principal's assets and nothing else."""

    code: JoinCode


class InventoryLogin(Struct):
    login: Label


class AddPrincipal(Struct):
    login: Label


class PrincipalInfo(Struct):
    id: PrincipalId


class KeyInfo(Struct):
    id: KeyId


class DisableTemplate(Struct):
    name: TemplateName
    version: int = Field(ge=1, le=1_000_000)


class Cancelled(Struct):
    cancelled: int
    """How many open deals this cancelled."""
