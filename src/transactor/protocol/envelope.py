"""The short record of a deal that every party signs."""

from enum import StrEnum
from typing import Literal, Self

from pydantic import Field, JsonValue, model_validator

from transactor.protocol.canonical import Digest, Salt, digest, salted_digest
from transactor.protocol.ids import (
    AgentId,
    ExchangeId,
    PrincipalId,
    RoleName,
    TemplateName,
    TransactionId,
)
from transactor.protocol.struct import Struct, Timestamp


class LinkKind(StrEnum):
    REPLACES = "replaces"
    FOLLOWS = "follows"
    REVERSES = "reverses"


class Link(Struct):
    kind: LinkKind
    transaction: TransactionId


class TemplateRef(Struct):
    name: TemplateName
    version: int = Field(ge=1)
    hash: Digest


class Party(Struct):
    role: RoleName
    agent: AgentId
    principal: PrincipalId
    """The person or company the agent signs for."""


class Content(Struct):
    """What the deal says. It stays out of the permanent log, so it can be erased."""

    terms: dict[str, JsonValue]
    preview: dict[str, JsonValue]
    salt: Salt

    def hash(self) -> Digest:
        return salted_digest(
            "transactor.content.v1", {"terms": self.terms, "preview": self.preview}, self.salt
        )


class Suggestion(Struct):
    """Other terms, sent with a rejection. They are signed but bind nobody."""

    terms: dict[str, JsonValue]
    salt: Salt

    def hash(self) -> Digest:
        return salted_digest("transactor.suggestion.v1", self.terms, self.salt)


class Envelope(Struct):
    format: Literal["transactor.envelope.v1"] = "transactor.envelope.v1"
    exchange: ExchangeId
    transaction: TransactionId
    template: TemplateRef
    parties: tuple[Party, ...] = Field(min_length=1)
    """The initiator comes first."""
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
        return self.parties[0].agent

    @property
    def agents(self) -> frozenset[AgentId]:
        return frozenset(party.agent for party in self.parties)

    @property
    def principals(self) -> frozenset[PrincipalId]:
        return frozenset(party.principal for party in self.parties)

    def party(self, agent: AgentId) -> Party | None:
        return next((party for party in self.parties if party.agent == agent), None)

    def hash(self) -> Digest:
        return digest("transactor.envelope.v1", self)
