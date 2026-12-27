"""What travels between a client and the exchange."""

import re
from typing import Literal

from pydantic import Field, JsonValue, model_validator

from transactor.protocol import canonical
from transactor.protocol.amounts import Amount, Money
from transactor.protocol.base import Struct, Text, Timestamp
from transactor.protocol.canonical import Digest, Salt
from transactor.protocol.envelope import (
    Content,
    Envelope,
    Link,
    LinkKind,
    Suggestion,
)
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


class RequestId(Text):
    """Chosen by the client.

    Sending the same one again returns the first result.
    """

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
    """An error, in the format of RFC 9457.

    Attributes:
        problem: A fixed code, such as `mandate-does-not-allow-it`.
    """

    type: Literal["about:blank"] = "about:blank"
    status: int
    title: str
    problem: str


class LoginInfo(Struct):
    """Where agents get their access tokens.

    Everything else is in the provider's own metadata.
    """

    issuer: str
    audience: str


class ExchangeInfo(Struct):
    """What an exchange says about itself.

    Attributes:
        key: Signs the receipts.
        handovers: How this key follows from the earlier ones.
        recovering_from: Only after a restore from a backup: agents should hand
            in what ended since then.
        recovery: Another one for every restore, so that agents know when to
            hand in everything again.
    """

    id: ExchangeId
    operator: PrincipalId
    key: PublicKey
    handovers: tuple[Token, ...] = ()
    login: LoginInfo
    recovering_from: Timestamp | None = None
    recovery: Digest | None = None


class TemplateInfo(Struct):
    """One kind of deal that the exchange offers.

    Attributes:
        about: What it is for, in a few sentences.
        roles: The initiator comes first.
        continues: It needs this link to an earlier deal.
        expires_after_seconds: Unless the initiator says something else.
        reversed_by: The kind of deal that gives everything back.
        terms: A JSON Schema.
    """

    name: TemplateName
    version: int
    hash: Digest
    about: str
    roles: tuple[RoleName, ...]
    public: bool
    continues: LinkKind | None = None
    expires_after_seconds: int
    reversed_by: TemplateName | None = None
    terms: dict[str, JsonValue]


class AgentInfo(Struct):
    """An agent, as others can find it."""

    id: AgentId
    principal: PrincipalId
    name: str


class BalanceInfo(Struct):
    """What one account holds of one asset.

    Attributes:
        held: The part of the total that is reserved.
    """

    account: AccountName
    issuer: PrincipalId
    asset: AssetName
    total: Amount
    held: Amount


class CreateTransaction(Struct):
    """Ask to draft a deal.

    Attributes:
        version: The newest version, unless given.
        others: Who takes each role. The sender is the initiator.
    """

    request: RequestId
    template: TemplateName
    version: int | None = Field(default=None, ge=1, le=1_000_000)
    terms: dict[str, JsonValue]
    others: dict[RoleName, AgentId] = Field(max_length=20)
    expires_after_seconds: int | None = Field(
        default=None, ge=1, le=315_360_000
    )
    link: Link | None = None


class SignTransaction(Struct):
    """A signed step on a deal.

    The signed statement says which step this is: propose, accept, reject...
    """

    token: Token
    suggestion: Suggestion | None = None


class StepInfo(Struct):
    """How a call to an outside service ended, or taking it back.

    Attributes:
        reference: What the service calls it, such as a payment ID.
        reason: Why it failed, in the words of the service.
    """

    service: ServiceName
    operation: Name
    undo: bool
    done: bool
    reference: str | None = None
    reason: str | None = None


class EscrowInfo(Struct):
    """Units of one asset that are in escrow."""

    issuer: PrincipalId
    asset: AssetName
    quantity: Amount


class TransactionInfo(Struct):
    """A deal as the exchange shows it.

    Attributes:
        approved: The owner of the agent that asks has approved it. The agent
            can now sign.
        steps: In the order in which they ended. Only its parties see them.
        in_escrow: What this deal still keeps in escrow. Only its parties see
            it.
    """

    id: TransactionId
    state: StateName
    envelope: Envelope
    content: Content
    signatures: tuple[RecordedSignature, ...]
    reason: str | None = None
    suggestion: Suggestion | None = None
    waiting_for_approval: bool = False
    approved: bool = False
    steps: tuple[StepInfo, ...] = ()
    in_escrow: tuple[EscrowInfo, ...] = ()


class TransactionList(Struct):
    """One page of deals.

    Attributes:
        next: Send this as `after` to read on.
    """

    items: tuple[TransactionInfo, ...]
    next: int | None = None


class SendMessage(Struct):
    """Ask to send a message to another agent.

    Attributes:
        token: The signed message. It names its files and their hashes.
        files: What is in them, in the same order.
    """

    token: Token
    files: tuple[Base64, ...] = Field(default=(), max_length=MOST_FILES)


class MessageInfo(Struct):
    """Everything about the message itself is in the token.

    Attributes:
        key: The sender's key at that time. That it is the sender's, only the
            exchange can say.
    """

    token: Token
    key: PublicKey
    sender_principal: PrincipalId


class WholeMessage(Struct):
    """A message with its files.

    Attributes:
        files: In the order in which the message names them.
    """

    info: MessageInfo
    files: tuple[Base64, ...]


class MessageList(Struct):
    """Oldest first.

    Attributes:
        earlier: Send this as `before` to read what came before.
    """

    items: tuple[MessageInfo, ...]
    earlier: int | None = None


class NewsMark(Text):
    """How far an agent has read. Only the exchange knows what is in it."""

    pattern = re.compile(r"[0-9a-f]{16}\.[0-9]{1,18}\.[0-9]{1,18}")


class News(Struct):
    """What others did since an agent last asked.

    Attributes:
        deals: As they are now, even if more than one thing happened to them.
        more: There is more. Ask again at once.
        mark: Send this as `after` next time.
    """

    deals: tuple[TransactionInfo, ...]
    messages: tuple[MessageInfo, ...]
    more: bool
    mark: NewsMark


class ReceiptInfo(Struct):
    """A receipt with what is needed to check it."""

    token: Token
    content: Content
    key: PublicKey


class RequestJoin(Struct):
    """Sent by a login that belongs to nobody yet.

    An agent sends its key, a stock system none.

    Attributes:
        proof: A key claim signed by the key itself.
    """

    key: PublicKey | None = None
    proof: Token | None = None


class JoinInfo(Struct):
    """The answer to a request to join.

    The principal compares this with what the agent's side shows, then approves
    the code.
    """

    code: JoinCode
    key: KeyId | None
    expires_at: Timestamp


class ReplaceKey(Struct):
    """Ask to change an agent's key.

    Attributes:
        proof: A key claim signed by the new key.
        approval: The same claim signed by the old key.
    """

    key: PublicKey
    proof: Token
    approval: Token


class MandateInfo(Struct):
    """An agent's mandate, as the exchange shows it.

    Attributes:
        hash: An agent names this in the statements it signs.
        used: What the agent has signed in the period that runs now. The mandate
            limits this.
    """

    hash: Digest
    mandate: dict[str, JsonValue]
    used: tuple[Money, ...]
    period_ends: Timestamp

    def is_genuine(self) -> bool:
        """Whether the hash belongs to this mandate."""
        content = {
            name: value
            for name, value in self.mandate.items()
            if name != "salt"
        }
        try:
            return self.hash == mandate_hash(
                content, Salt(str(self.mandate["salt"]))
            )
        except (KeyError, ValueError):
            return False


def mandate_hash(content: dict[str, JsonValue], salt: Salt) -> Digest:
    """The salted hash of a mandate without its salt."""
    return canonical.salted_digest("transactor.mandate.v1", content, salt)


class ApproveTransaction(Struct):
    """An owner's approval of one envelope for one agent."""

    transaction: TransactionId
    agent: AgentId
    envelope: Digest


class ChangeAsset(Struct):
    """Ask to issue or remove units.

    Attributes:
        owner: Who receives new units. The issuer itself, unless the operator
            names someone else.
    """

    request: RequestId
    change: Literal["issue", "remove"]
    asset: AssetName
    quantity: Amount
    account: AccountName
    owner: PrincipalId | None = None


class KeyInfo(Struct):
    """The ID of a key."""

    id: KeyId


class HandIn(Struct):
    """What an agent still knows about a deal, after a restore.

    The exchange was restored from a backup. Exactly one of the two fields is
    set.

    Attributes:
        receipt: If the deal ended.
        unfinished: If the agent signed it and never heard how it ended.
    """

    receipt: ReceiptInfo | None = None
    unfinished: TransactionInfo | None = None

    @model_validator(mode="after")
    def _check(self) -> "HandIn":
        if (self.receipt is None) == (self.unfinished is None):
            raise ValueError("hand in either a receipt or an unfinished deal")
        return self
