"""The short record of a deal that every party signs."""

from enum import StrEnum
from typing import Literal, Self

from pydantic import Field, JsonValue, model_validator

from transactor.protocol import canonical
from transactor.protocol.base import Struct, Timestamp
from transactor.protocol.canonical import Digest, Salt
from transactor.protocol.ids import (
    AgentId,
    ExchangeId,
    PrincipalId,
    RoleName,
    TemplateName,
    TransactionId,
)


class LinkKind(StrEnum):
    """How a deal is connected to an earlier one."""

    REPLACES = "replaces"
    FOLLOWS = "follows"
    REVERSES = "reverses"


class Link(Struct):
    """The earlier deal that a deal is connected to, and how."""

    kind: LinkKind
    transaction: TransactionId


class TemplateRef(Struct):
    """Exactly which version of which template a deal uses."""

    name: TemplateName
    version: int = Field(ge=1)
    hash: Digest


class Party(Struct):
    """Who has one role in a deal.

    Attributes:
        principal: The person or company the agent signs for.
    """

    role: RoleName
    agent: AgentId
    principal: PrincipalId


class Content(Struct):
    """What the deal says.

    It stays out of the permanent log, so it can be erased.

    Attributes:
        preview: Everything a commit will do.
    """

    terms: dict[str, JsonValue]
    preview: dict[str, JsonValue]
    salt: Salt

    def hash(self) -> Digest:
        """The salted hash that the envelope holds."""
        return canonical.salted_digest(
            "transactor.content.v1",
            {"terms": self.terms, "preview": self.preview},
            self.salt,
        )


class Suggestion(Struct):
    """Other terms, sent with a rejection. They are signed but bind nobody."""

    terms: dict[str, JsonValue]
    salt: Salt

    def hash(self) -> Digest:
        """The salted hash that the signed rejection names."""
        return canonical.salted_digest(
            "transactor.suggestion.v1", self.terms, self.salt
        )


class Envelope(Struct):
    """The record that every party signs.

    Each role appears once, and no agent has two roles.

    Attributes:
        parties: The initiator comes first.
        content: The hash of the deal's `Content`.
        expires_at: The deadline for signing.
    """

    format: Literal["transactor.envelope.v1"] = "transactor.envelope.v1"
    exchange: ExchangeId
    transaction: TransactionId
    template: TemplateRef
    parties: tuple[Party, ...] = Field(min_length=1)
    content: Digest
    expires_at: Timestamp
    link: Link | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if len({party.role for party in self.parties}) != len(self.parties):
            raise ValueError("each role can appear only once")
        if len({party.agent for party in self.parties}) != len(self.parties):
            raise ValueError("an agent cannot make a deal with itself")
        if self.link is not None and self.link.transaction == self.transaction:
            raise ValueError("a transaction cannot be linked to itself")
        return self

    @property
    def initiator(self) -> AgentId:
        """The agent that drafts the deal and commits it."""
        return self.parties[0].agent

    @property
    def agents(self) -> frozenset[AgentId]:
        """The agents of all parties."""
        return frozenset(party.agent for party in self.parties)

    @property
    def principals(self) -> frozenset[PrincipalId]:
        """The owners that the parties sign for."""
        return frozenset(party.principal for party in self.parties)

    def party(self, agent: AgentId) -> Party | None:
        """The party of this agent, or None if it is not one."""
        return next(
            (party for party in self.parties if party.agent == agent), None
        )

    def hash(self) -> Digest:
        """The hash that signed statements name."""
        return canonical.digest("transactor.envelope.v1", self)
