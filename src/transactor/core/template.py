"""How a developer defines one kind of deal."""

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, ClassVar, Final, cast

from pydantic import ConfigDict, Field, JsonValue

from transactor.core.deal import (
    Commitment,
    Condition,
    Deal,
    EscrowRule,
    Moved,
    Plan,
    PlannedCall,
    PlannedHold,
)
from transactor.core.ledger import ESCROW, MAIN, AccountId, AssetId
from transactor.core.states import Committed, StepResult, Transaction
from transactor.protocol.amounts import Amount, Money
from transactor.protocol.canonical import Digest, Salt, digest
from transactor.protocol.envelope import Content, Envelope, Link, LinkKind, Party, TemplateRef
from transactor.protocol.ids import (
    AccountName,
    AssetName,
    Currency,
    ExchangeId,
    Name,
    PrincipalId,
    RoleName,
    ServiceName,
    TemplateName,
    TransactionId,
)
from transactor.protocol.struct import Struct


class TemplateError(Exception):
    """The template, or the terms given to it, cannot make a valid deal."""


class Terms(Struct):
    """The fields of a deal. Each template defines its own.

    The text below a field explains it to the agents, like this one does to you.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)


PERSONAL: Final[Any] = Field(json_schema_extra={"personal": True})
"""Marks a field with personal data: `name: Annotated[str, PERSONAL]`. The exchange then erases
what the deal said, some time after it can no longer be refunded."""


def has_personal_data(terms: type[Terms]) -> bool:
    """Also finds marked fields inside other fields."""
    return _marks_personal(terms.model_json_schema())


def _marks_personal(schema: object) -> bool:
    if isinstance(schema, dict):
        found = cast(dict[str, object], schema)
        return found.get("personal") is True or any(map(_marks_personal, found.values()))
    return isinstance(schema, list) and any(map(_marks_personal, cast(list[object], schema)))


class Issuer(Enum):
    OPERATOR = "operator"


OPERATOR: Final = Issuer.OPERATOR
"""Issues the assets everyone shares, such as credits."""


@dataclass(frozen=True, slots=True)
class Asset:
    issuer: RoleName | Issuer
    name: AssetName


@dataclass(frozen=True, slots=True)
class Account:
    owner: RoleName
    name: AccountName = MAIN


@dataclass(frozen=True, slots=True)
class Escrow:
    """An account that belongs to this deal alone."""

    rules: tuple["Unlock", ...]


@dataclass(frozen=True, slots=True)
class OriginalEscrow:
    """The escrow account of the deal this one is linked to."""


@dataclass(frozen=True, slots=True)
class Unlock:
    """These roles, signing together, can send the units to a role."""

    signers: tuple[RoleName, ...]
    to: RoleName
    not_before: datetime | None = None


@dataclass(frozen=True, slots=True)
class Hold:
    """Reserve units at commit, and move them once every effect has succeeded."""

    asset: Asset
    quantity: Amount
    source: Account | OriginalEscrow
    to: Account | Escrow


@dataclass(frozen=True, slots=True)
class Call:
    """An action at an outside service. List what it moves, so refunds can be limited."""

    service: ServiceName
    operation: Name
    request: Mapping[str, JsonValue]
    moves: Sequence[Money]
    wait_at_most: timedelta
    final: bool = False
    """True if it cannot be undone. Only the last effect can be final."""


type Effect = Hold | Call


@dataclass(frozen=True, slots=True)
class AtLeast:
    """The role must have this much free."""

    role: RoleName
    asset: Asset
    quantity: Amount


@dataclass(frozen=True, slots=True)
class Original:
    """The deal this one is linked to. Its parties can receive units without signing again."""

    parties: tuple[Party, ...]
    terms: Mapping[str, JsonValue]
    results: tuple[StepResult, ...]
    """What the outside services answered. Empty for someone who was not a party."""


@dataclass(frozen=True, slots=True)
class Request[T: Terms]:
    """What a template works from."""

    terms: T
    parties: Mapping[RoleName, Party]
    original: Original | None = None


class Template[T: Terms](ABC):
    name: ClassVar[TemplateName]
    version: ClassVar[int]
    about: ClassVar[str]
    """Tells an agent what this deal is for, who starts it, and what it should know first."""
    initiator: ClassVar[RoleName]
    others: ClassVar[tuple[RoleName, ...]] = ()
    services: ClassVar[tuple[ServiceName, ...]] = ()
    """Every outside service that a call can go to."""
    expires_after: ClassVar[timedelta]
    expires_at_most: ClassVar[timedelta]
    public: ClassVar[bool] = False
    continues: ClassVar[LinkKind | None] = None
    """Set this if the deal only makes sense with a link: REVERSES for a refund, or FOLLOWS
    for something like confirming delivery."""
    reversed_by: ClassVar[TemplateName | None] = None
    refund_period: ClassVar[timedelta | None] = None

    @property
    @abstractmethod
    def terms(self) -> type[T]:
        """The class that describes this template's terms."""

    @abstractmethod
    def effects(self, request: Request[T]) -> Sequence[Effect]:
        """What a commit does, in order. Holds come first and a final call comes last."""

    def commitments(self, request: Request[T]) -> Mapping[RoleName, Sequence[Money]]:
        """How much each role commits. Mandates are checked against this."""
        del request
        return {}

    def conditions(self, request: Request[T]) -> Sequence[AtLeast]:
        del request
        return ()


def template_hash[T: Terms](
    template: Template[T], source: str, addresses: Mapping[ServiceName, str]
) -> Digest:
    """Fixes the declaration, the code and the addresses its own calls go to."""
    period = template.refund_period
    declaration: dict[str, JsonValue] = {
        "name": template.name,
        "version": template.version,
        "about": template.about,
        "roles": [template.initiator, *template.others],
        "expires_after": _seconds(template.expires_after),
        "expires_at_most": _seconds(template.expires_at_most),
        "public": template.public,
        "continues": template.continues,
        "reversed_by": template.reversed_by,
        "refund_period": None if period is None else _seconds(period),
        "source": source,
        "addresses": {str(name): addresses.get(name) for name in template.services},
    }
    return digest("transactor.template.v1", declaration)


@dataclass(frozen=True, slots=True, kw_only=True)
class DraftRequest[T: Terms]:
    """Everything needed to draft a deal, including the time and the random values."""

    template: Template[T]
    template_hash: Digest
    terms: T
    parties: tuple[Party, ...]
    exchange: ExchangeId
    operator: PrincipalId
    transaction: TransactionId
    salt: Salt
    now: datetime
    expires_after: timedelta | None = None
    link: Link | None = None
    linked: Transaction | None = None
    """The deal the link names, if it exists."""


def draft_deal[T: Terms](request: DraftRequest[T]) -> Deal:
    """Work out exactly what a commit will do. The result is what every party signs."""
    template = request.template
    roles = (template.initiator, *template.others)
    if tuple(party.role for party in request.parties) != roles:
        raise TemplateError(f"this deal needs these roles, in this order: {', '.join(roles)}")

    lifetime = request.expires_after
    if lifetime is None:
        lifetime = template.expires_after
    if not timedelta(0) < lifetime <= template.expires_at_most:
        raise TemplateError("the deadline is outside what the template allows")

    try:
        plan = _Planner(request, _original(request)).plan()
        content = Content(
            terms=request.terms.model_dump(mode="json"),
            preview=plan.model_dump(mode="json"),
            salt=request.salt,
        )
        content_hash = content.hash()
    except ValueError as error:
        raise TemplateError("these terms do not work, perhaps a number is too long") from error
    period = template.refund_period
    return Deal(
        envelope=Envelope(
            exchange=request.exchange,
            transaction=request.transaction,
            template=TemplateRef(
                name=template.name, version=template.version, hash=request.template_hash
            ),
            parties=request.parties,
            content=content_hash,
            expires_at=request.now + lifetime,
            link=request.link,
        ),
        plan=plan,
        content=content,
        public=template.public,
        personal=has_personal_data(template.terms),
        continues=template.continues,
        reversed_by=template.reversed_by,
        refund_seconds=None if period is None else _seconds(period),
    )


def _original[T: Terms](request: DraftRequest[T]) -> Original | None:
    """What the template can read of the linked deal.

    Checked here and not only when signing, because the preview could show private details.
    The error is always the same, so it does not reveal whether a deal exists.
    """
    kind = None if request.link is None else request.link.kind
    if request.template.continues not in {None, kind}:
        raise TemplateError(f"this kind of deal needs a link: {request.template.continues}")
    if request.link is None:
        return None
    error = TemplateError("there is no deal like this that you can link to")
    if request.linked is None:
        raise error
    envelope = request.linked.deal.envelope
    agents = {party.agent for party in request.parties}
    is_party = agents <= envelope.agents
    if envelope.transaction != request.link.transaction:
        raise error
    if not is_party and not (request.linked.deal.public and kind is LinkKind.FOLLOWS):
        raise error
    if kind is LinkKind.REVERSES and request.linked.deal.reversed_by != request.template.name:
        raise error
    results = request.linked.results if isinstance(request.linked, Committed) else None
    if results is None and kind is not LinkKind.REPLACES:
        raise error
    return Original(
        parties=envelope.parties,
        terms=request.linked.deal.content.terms,
        results=results if results and is_party else (),
    )


class _Planner[T: Terms]:
    """Replaces the roles in a template's effects with the actual parties."""

    def __init__(self, request: DraftRequest[T], original: Original | None) -> None:
        self._request = request
        self._original = original
        self._parties = {party.role: party for party in request.parties}
        earlier = original.parties if original else ()
        self._known = {party.role: party for party in earlier} | self._parties

    def plan(self) -> Plan:
        template = self._request.template
        view = Request(self._request.terms, self._parties, self._original)
        effects = template.effects(view)
        holds = tuple(self._hold(item) for item in effects if isinstance(item, Hold))
        calls = tuple(self._call(item) for item in effects if isinstance(item, Call))

        if any(isinstance(item, Hold) for item in effects[len(holds) :]):
            raise TemplateError("holds must come before every call")
        if any(call.final for call in calls[:-1]):
            raise TemplateError("only the last effect can be final")

        in_escrow = [hold.asset for hold in holds if hold.escrow]
        if len(set(in_escrow)) != len(in_escrow):
            raise TemplateError("a deal can put each asset in escrow only once")

        plan = Plan(
            holds=holds,
            calls=calls,
            commitments=tuple(
                Commitment(agent=self._party(role).agent, amounts=tuple(amounts))
                for role, amounts in template.commitments(view).items()
            ),
            conditions=tuple(
                Condition(
                    agent=self._party(item.role).agent,
                    account=self._account(Account(item.role)),
                    asset=self._asset(item.asset),
                    at_least=item.quantity,
                )
                for item in template.conditions(view)
            ),
        )
        self._check_commitments(plan)
        return plan

    def _check_commitments(self, plan: Plan) -> None:
        """Money that moves must be in someone's commitments, so a mandate is checked."""
        if self._request.template.continues is LinkKind.REVERSES:
            return
        agents = [party.agent for party in self._request.parties]
        for thing, quantity in plan.moved().items():
            if isinstance(thing, Currency) and all(
                plan.committed_to(agent, thing) < quantity for agent in agents
            ):
                raise TemplateError(f"the deal moves more {thing} than any role commits")

    def _party(self, role: RoleName) -> Party:
        """Someone who signs this deal."""
        if role not in self._parties:
            raise TemplateError(f"{role} does not sign this deal")
        return self._parties[role]

    def _anyone(self, role: RoleName) -> Party:
        """Someone who signs this deal, or signed the original."""
        if role not in self._known:
            raise TemplateError(f"there is no role called {role}")
        return self._known[role]

    def _asset(self, asset: Asset) -> AssetId:
        if isinstance(asset.issuer, Issuer):
            return AssetId(issuer=self._request.operator, name=asset.name)
        return AssetId(issuer=self._anyone(asset.issuer).principal, name=asset.name)

    def _account(self, account: Account) -> AccountId:
        return AccountId(owner=self._anyone(account.owner).principal, name=account.name)

    def _hold(self, hold: Hold) -> PlannedHold:
        if not hold.quantity:
            raise TemplateError("a hold must be for more than zero")
        if isinstance(hold.source, OriginalEscrow):
            if self._request.link is None:
                raise TemplateError("only a linked deal can use the original's escrow")
            source = AccountId(owner=self._request.link.transaction, name=ESCROW)
        else:
            self._party(hold.source.owner)
            source = self._account(hold.source)

        rules: tuple[EscrowRule, ...] = ()
        if isinstance(hold.to, Escrow):
            target = AccountId(owner=self._request.transaction, name=ESCROW)
            rules = tuple(self._rule(rule) for rule in hold.to.rules)
            if not rules:
                raise TemplateError("escrow needs at least one rule, or units could never leave")
        else:
            target = self._account(hold.to)
        if source == target:
            raise TemplateError("a hold must move units to another account")
        return PlannedHold(
            asset=self._asset(hold.asset),
            quantity=hold.quantity,
            source=source,
            target=target,
            escrow=rules,
        )

    def _rule(self, rule: Unlock) -> EscrowRule:
        if rule.not_before is not None and rule.not_before <= self._request.now:
            raise TemplateError("the time from which escrow opens has already passed")
        return EscrowRule(
            signers=tuple(self._party(role).principal for role in rule.signers),
            to=self._party(rule.to).principal,
            not_before=rule.not_before,
        )

    def _call(self, call: Call) -> PlannedCall:
        if call.service not in self._request.template.services:
            raise TemplateError(f"the template does not declare the service {call.service}")
        return PlannedCall(
            service=call.service,
            operation=call.operation,
            request=dict(call.request),
            final=call.final,
            wait_at_most_seconds=_seconds(call.wait_at_most),
            moves=tuple(Moved(thing=m.currency, quantity=m.amount) for m in call.moves),
        )


def _seconds(duration: timedelta) -> int:
    seconds = int(duration.total_seconds())
    if timedelta(seconds=seconds) != duration:
        raise TemplateError("durations must be whole seconds")
    return seconds
