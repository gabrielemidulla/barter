"""Templates and an in-memory exchange for the tests.

The Exchange does what the real server will do, without a database: load the facts, ask the
core, save the decision.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from transactor.core import effects as fx
from transactor.core import transitions
from transactor.core.deal import Deal
from transactor.core.decisions import Decision, Refused, WaitsForApproval
from transactor.core.facts import Facts, LinkedFacts, PartyFacts, Thing
from transactor.core.ledger import MAIN, AccountId, AssetId, Issue, Ledger
from transactor.core.mandates import Limit, Mandate, Period
from transactor.core.receipts import receipt_for
from transactor.core.states import (
    Accepted,
    Cancelled,
    Committed,
    Committing,
    Draft,
    Proposed,
    RolledBack,
    Stuck,
    Transaction,
)
from transactor.core.template import (
    OPERATOR,
    Account,
    Asset,
    AtLeast,
    Call,
    DraftRequest,
    Effect,
    Escrow,
    Hold,
    OriginalEscrow,
    Request,
    Template,
    Terms,
    Unlock,
    draft_deal,
)
from transactor.protocol.amounts import ZERO, Amount, Money
from transactor.protocol.canonical import Digest, Salt, digest
from transactor.protocol.envelope import Link, LinkKind, Party, Suggestion
from transactor.protocol.ids import (
    AccountName,
    AgentId,
    AssetName,
    Currency,
    ExchangeId,
    MandateId,
    Name,
    PrincipalId,
    RoleName,
    ServiceName,
    TemplateName,
    TransactionId,
)
from transactor.protocol.keys import PrivateKey
from transactor.protocol.receipts import SignedReceipt, issue
from transactor.protocol.statements import Action, SignedStatement, sign
from transactor.protocol.struct import Timestamp

BUYER, SELLER = RoleName("buyer"), RoleName("seller")
EUR = Currency("EUR")
SENSOR, CREDITS, BUDGET = AssetName("sensor"), AssetName("credits"), AssetName("budget-eur")
SPENT, SOLD = AccountName("spent"), AccountName("sold")
NOW = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)
EXCHANGE = ExchangeId("exc_test")
OPERATOR_ID = PrincipalId("prn_operator")
SALT = Salt("5a" * 32)
LONGEST_CALL = timedelta(minutes=1)
SERVICE = fx.Service(can_look_up=True, recognises_repeats=True, longest_call=LONGEST_CALL)


class OrderTerms(Terms):
    item: AssetName
    quantity: Amount
    unit_price: Money

    @property
    def total(self) -> Money:
        return self.unit_price.times(self.quantity)


class PurchaseOrder(Template[OrderTerms]):
    name = TemplateName("purchase-order")
    version = 1
    initiator = BUYER
    others = (SELLER,)
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)
    reversed_by = TemplateName("refund")
    refund_period = timedelta(days=30)

    @property
    def terms(self) -> type[OrderTerms]:
        return OrderTerms

    def commitments(self, request: Request[OrderTerms]) -> Mapping[RoleName, Sequence[Money]]:
        total = request.terms.total
        return {BUYER: [total], SELLER: [total]}

    def conditions(self, request: Request[OrderTerms]) -> Sequence[AtLeast]:
        return [AtLeast(SELLER, Asset(SELLER, request.terms.item), request.terms.quantity)]

    def effects(self, request: Request[OrderTerms]) -> Sequence[Effect]:
        terms = request.terms
        budget, stock = Asset(BUYER, BUDGET), Asset(SELLER, terms.item)
        return [
            Hold(budget, terms.total.amount, Account(BUYER), to=Account(BUYER, SPENT)),
            Hold(stock, terms.quantity, Account(SELLER), to=Account(SELLER, SOLD)),
            Call(
                service=ServiceName("payments"),
                operation=Name("charge"),
                request={"amount": str(terms.total.amount), "currency": terms.total.currency},
                moves=[terms.total],
                wait_at_most=timedelta(hours=1),
            ),
            Call(
                service=ServiceName("fulfilment"),
                operation=Name("ship"),
                request={"item": terms.item, "quantity": str(terms.quantity)},
                moves=[],
                wait_at_most=timedelta(hours=1),
                final=True,
            ),
        ]


class ReturnTerms(Terms):
    item: AssetName
    quantity: Amount
    money: Money


class Refund(Template[ReturnTerms]):
    continues = LinkKind.REVERSES
    name = TemplateName("refund")
    version = 1
    initiator = SELLER
    others = (BUYER,)
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)

    @property
    def terms(self) -> type[ReturnTerms]:
        return ReturnTerms

    def effects(self, request: Request[ReturnTerms]) -> Sequence[Effect]:
        terms = request.terms
        assert request.original is not None
        payment = request.original.results[0].reference
        budget, stock = Asset(BUYER, BUDGET), Asset(SELLER, terms.item)
        holds: list[Effect] = []
        if terms.money.amount:
            holds.append(Hold(budget, terms.money.amount, Account(BUYER, SPENT), Account(BUYER)))
        if terms.quantity:
            holds.append(Hold(stock, terms.quantity, Account(SELLER, SOLD), Account(SELLER)))
        if terms.money.amount:
            holds.append(
                Call(
                    service=ServiceName("payments"),
                    operation=Name("refund"),
                    request={"payment": payment, "amount": str(terms.money.amount)},
                    moves=[terms.money],
                    wait_at_most=timedelta(hours=1),
                    final=True,
                )
            )
        return holds


class WorkTerms(Terms):
    credits: Amount
    deadline: Timestamp


class PaidWork(Template[WorkTerms]):
    """Credits wait in escrow until the buyer confirms, or reclaims them after the deadline."""

    name = TemplateName("paid-work")
    version = 1
    initiator = BUYER
    others = (SELLER,)
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)

    @property
    def terms(self) -> type[WorkTerms]:
        return WorkTerms

    def effects(self, request: Request[WorkTerms]) -> Sequence[Effect]:
        rules = (
            Unlock((BUYER,), to=SELLER),
            Unlock((BUYER,), to=BUYER, not_before=request.terms.deadline),
        )
        credits_ = Asset(OPERATOR, CREDITS)
        return [Hold(credits_, request.terms.credits, Account(BUYER), to=Escrow(rules))]


class UnlockTerms(Terms):
    credits: Amount
    to: RoleName


class UnlockWork(Template[UnlockTerms]):
    """The buyer signs alone. The seller of the original deal can still be paid."""

    continues = LinkKind.FOLLOWS

    name = TemplateName("unlock-work")
    version = 1
    initiator = BUYER
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)

    @property
    def terms(self) -> type[UnlockTerms]:
        return UnlockTerms

    def effects(self, request: Request[UnlockTerms]) -> Sequence[Effect]:
        terms = request.terms
        target = Account(terms.to)
        return [Hold(Asset(OPERATOR, CREDITS), terms.credits, OriginalEscrow(), to=target)]


class ListingTerms(Terms):
    item: AssetName


class Listing(Template[ListingTerms]):
    name = TemplateName("listing")
    version = 1
    initiator = SELLER
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)
    public = True
    reversed_by = TemplateName("close-listing")

    @property
    def terms(self) -> type[ListingTerms]:
        return ListingTerms

    def effects(self, request: Request[ListingTerms]) -> Sequence[Effect]:
        del request
        return ()


class CloseListing(Listing):
    continues = LinkKind.REVERSES
    name = TemplateName("close-listing")
    public = False
    reversed_by = None


ALL_TEMPLATES = tuple(
    t.name for t in (PurchaseOrder, Refund, PaidWork, UnlockWork, Listing, CloseListing)
)


@dataclass
class Agent:
    id: AgentId
    principal: PrincipalId
    key: PrivateKey
    mandate: Mandate | None
    revoked: bool = False


def make_agent(name: str, per_deal: str = "1500", per_period: str = "3000") -> Agent:
    agent, principal = AgentId(f"agt_{name}"), PrincipalId(f"prn_{name}")
    mandate = Mandate(
        id=MandateId(f"mnd_{name}"),
        principal=principal,
        agent=agent,
        templates=ALL_TEMPLATES,
        limits=(Limit(currency=EUR, per_deal=Amount(per_deal), per_period=Amount(per_period)),),
        period=Period.MONTH,
        expires_at=NOW + timedelta(days=365),
        salt=SALT,
    )
    return Agent(agent, principal, PrivateKey.generate(), mandate)


type Result = Decision[Transaction] | Refused | WaitsForApproval


@dataclass
class Exchange:
    now: datetime = NOW
    agents: dict[AgentId, Agent] = field(default_factory=dict[AgentId, Agent])
    ledger: Ledger = field(default_factory=Ledger)
    deals: dict[TransactionId, Transaction] = field(
        default_factory=dict[TransactionId, Transaction]
    )
    approvals: set[tuple[AgentId, Digest]] = field(default_factory=set[tuple[AgentId, Digest]])
    receipts: dict[TransactionId, SignedReceipt] = field(
        default_factory=dict[TransactionId, SignedReceipt]
    )
    key: PrivateKey = field(default_factory=PrivateKey.generate)
    disabled: set[TemplateName] = field(default_factory=set[TemplateName])
    last_entry: Digest = field(default_factory=lambda: digest("start", None))

    def join(self, agent: Agent) -> Agent:
        self.agents[agent.id] = agent
        return agent

    def give(self, owner: PrincipalId, issuer: PrincipalId, name: AssetName, count: str) -> None:
        account = AccountId(owner=owner, name=MAIN)
        self.ledger = self.ledger.apply(
            [Issue(AssetId(issuer=issuer, name=name), account, Amount(count))]
        )

    def available(self, owner: PrincipalId, issuer: PrincipalId, name: AssetName) -> Amount:
        account = AccountId(owner=owner, name=MAIN)
        return self.ledger.balance(account, AssetId(issuer=issuer, name=name)).available

    # What agents do

    def draft[T: Terms](
        self,
        template: Template[T],
        terms: T,
        *agents: Agent,
        link: tuple[LinkKind, TransactionId] | None = None,
        expires_after: timedelta | None = None,
    ) -> TransactionId:
        transaction = TransactionId(f"txn_{len(self.deals) + 1}")
        roles = (template.initiator, *template.others)
        deal = draft_deal(
            DraftRequest(
                template=template,
                template_hash=digest("template", template.name),
                terms=terms,
                parties=tuple(
                    Party(role=role, agent=agent.id, principal=agent.principal)
                    for role, agent in zip(roles, agents, strict=True)
                ),
                exchange=EXCHANGE,
                operator=OPERATOR_ID,
                transaction=transaction,
                salt=SALT,
                now=self.now,
                expires_after=expires_after,
                link=None if link is None else Link(kind=link[0], transaction=link[1]),
                linked=None if link is None else self.deals.get(link[1]),
            )
        )
        self.deals[transaction] = Draft(deal)
        return transaction

    def propose(self, transaction: TransactionId, agent: Agent) -> Result:
        state = self.deals[transaction]
        assert isinstance(state, Draft)
        signed = self.signed(state.deal, agent, Action.PROPOSE)
        return self.save(transitions.propose(state, agent.id, signed, self.facts(state.deal)))

    def accept(self, transaction: TransactionId, agent: Agent) -> Result:
        state = self.deals[transaction]
        assert isinstance(state, Proposed)
        signed = self.signed(state.deal, agent, Action.ACCEPT)
        return self.save(transitions.accept(state, agent.id, signed, self.facts(state.deal)))

    def reject(
        self, transaction: TransactionId, agent: Agent, suggestion: Suggestion | None = None
    ) -> Result:
        state = self.deals[transaction]
        assert isinstance(state, Proposed)
        envelope = state.deal.envelope.hash()
        hashed = suggestion.hash() if suggestion else None
        signed = sign(agent.key, envelope, Action.REJECT, suggestion=hashed)
        facts = self.facts(state.deal)
        return self.save(transitions.reject(state, agent.id, signed, facts, suggestion))

    def withdraw(self, transaction: TransactionId, agent: Agent) -> Result:
        state = self.deals[transaction]
        assert isinstance(state, Proposed | Accepted)
        signed = self.signed(state.deal, agent, Action.WITHDRAW)
        return self.save(transitions.withdraw(state, agent.id, signed, self.facts(state.deal)))

    def commit(self, transaction: TransactionId, agent: Agent) -> Result:
        state = self.deals[transaction]
        assert isinstance(state, Accepted)
        signed = self.signed(state.deal, agent, Action.COMMIT)
        return self.save(transitions.commit(state, agent.id, signed, self.facts(state.deal)))

    def agree(self, transaction: TransactionId, *agents: Agent) -> None:
        """Everyone signs: the first agent proposes and the others accept."""
        ok(self.propose(transaction, agents[0]))
        for agent in agents[1:]:
            ok(self.accept(transaction, agent))

    # What the server does

    def signed(self, deal: Deal, agent: Agent, action: Action) -> SignedStatement:
        needs_mandate = action in {Action.PROPOSE, Action.ACCEPT, Action.COMMIT}
        mandate = agent.mandate.hash() if agent.mandate and needs_mandate else None
        if needs_mandate and mandate is None:
            mandate = digest("none", None)
        return sign(agent.key, deal.envelope.hash(), action, mandate=mandate)

    def facts(self, deal: Deal) -> Facts:
        transaction, link = deal.envelope.transaction, deal.envelope.link
        return Facts(
            now=self.now,
            parties={
                agent: PartyFacts(
                    key=None if self.agents[agent].revoked else self.agents[agent].key.public,
                    mandate=self.agents[agent].mandate,
                    used=self.used(agent, deal),
                    approved=(agent, deal.envelope.hash()) in self.approvals,
                )
                for agent in deal.envelope.agents
            },
            ledger=self.ledger,
            template_enabled=deal.envelope.template.name not in self.disabled,
            linked=None if link is None else self.linked(link, but_not=transaction),
        )

    def used(self, agent: AgentId, but_not: Deal) -> dict[Currency, Amount]:
        mandate = self.agents[agent].mandate
        if mandate is None:
            return {}
        mine = first_signature(self.deals[but_not.envelope.transaction], agent) or self.now
        period = mandate.period.start(mine)
        used: dict[Currency, Amount] = {}
        link = but_not.envelope.link
        for transaction, state in self.deals.items():
            if transaction == but_not.envelope.transaction or isinstance(
                state, Cancelled | RolledBack
            ):
                continue
            if (
                link == Link(kind=LinkKind.REPLACES, transaction=transaction)
                and isinstance(self.deals[but_not.envelope.transaction], Draft)
                and isinstance(state, Proposed | Accepted)
            ):
                continue
            signed_at = first_signature(state, agent)
            if signed_at is not None and mandate.period.start(signed_at) == period:
                for money in state.deal.plan.committed_by(agent):
                    used[money.currency] = used.get(money.currency, ZERO) + money.amount
        return used

    def linked(self, link: Link, but_not: TransactionId) -> LinkedFacts:
        returned: dict[Thing, Amount] = {}
        reversals, replacement = 0, None
        for transaction, state in self.deals.items():
            if (
                transaction != but_not
                and state.deal.envelope.link
                == Link(kind=LinkKind.REPLACES, transaction=link.transaction)
                and not isinstance(state, Draft)
                and state.signatures
            ):
                replacement = transaction
        for transaction, state in self.deals.items():
            other = state.deal.envelope.link
            if (
                transaction != but_not
                and other == Link(kind=LinkKind.REVERSES, transaction=link.transaction)
                and isinstance(state, Committing | Stuck | Committed)
            ):
                reversals += 1
                for thing, quantity in state.deal.plan.moved().items():
                    returned[thing] = returned.get(thing, ZERO) + quantity
        return LinkedFacts(self.deals[link.transaction], returned, reversals, replacement)

    def save[S: Transaction](
        self, result: Decision[S] | Refused | WaitsForApproval
    ) -> Decision[S] | Refused | WaitsForApproval:
        if isinstance(result, Decision):
            self.ledger = self.ledger.apply(result.ledger)
            for state in (result.replaced, result.state):
                if state is not None:
                    self.deals[state.deal.envelope.transaction] = state
                    self._issue_receipt(state)
        return result

    def _issue_receipt(self, state: Transaction) -> None:
        if isinstance(state, Committed | Cancelled | RolledBack) and state.signatures:
            receipt = receipt_for(state, previous_entry=self.last_entry, results_salt=SALT)
            self.receipts[state.deal.envelope.transaction] = issue(receipt, self.key)
            self.last_entry = digest("entry", receipt)

    def run_worker(self, transaction: TransactionId, *answers: fx.Answer) -> Transaction:
        """Send each step once and give it the next answer."""
        service = SERVICE
        for answer in answers:
            state = self.deals[transaction]
            assert isinstance(state, Committing)
            if state.started_at is None:
                state = replace(state, started_at=self.now)
                self.deals[transaction] = state
            result = fx.after_answer(state, answer, service, self.now)
            if isinstance(result, Decision):
                self.save(result)
        return self.deals[transaction]


def first_signature(state: Transaction, agent: AgentId) -> datetime | None:
    if isinstance(state, Draft):
        return None
    return next((s.recorded_at for s in state.signatures if s.agent == agent), None)


def ok(result: Result) -> Transaction:
    assert isinstance(result, Decision), result
    return result.state


def order(quantity: str = "50", price: str = "27") -> OrderTerms:
    return OrderTerms(
        item=SENSOR, quantity=Amount(quantity), unit_price=Money(amount=Amount(price), currency=EUR)
    )


def giving_back(quantity: str, money: str) -> ReturnTerms:
    return ReturnTerms(
        item=SENSOR, quantity=Amount(quantity), money=Money(amount=Amount(money), currency=EUR)
    )
