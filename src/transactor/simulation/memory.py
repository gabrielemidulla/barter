"""An exchange without a database, for tests of rules and templates.

It does what the real server does: load the facts, ask the core, save the decision.
"""

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from transactor.core import effects as fx
from transactor.core import transitions
from transactor.core.deal import Deal
from transactor.core.decisions import Decision, Refused, WaitsForApproval
from transactor.core.facts import Facts, LinkedFacts, PartyFacts, Thing
from transactor.core.ledger import MAIN, AccountId, AssetId, Issue, Ledger
from transactor.core.mandates import Mandate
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
from transactor.core.template import DraftRequest, Template, Terms, draft_deal
from transactor.protocol.amounts import ZERO, Amount
from transactor.protocol.canonical import Digest, Salt, digest
from transactor.protocol.envelope import Link, LinkKind, Party, Suggestion
from transactor.protocol.ids import (
    AgentId,
    AssetName,
    Currency,
    ExchangeId,
    PrincipalId,
    TemplateName,
    TransactionId,
)
from transactor.protocol.keys import PrivateKey
from transactor.protocol.receipts import SignedReceipt, issue
from transactor.protocol.statements import Action, SignedStatement, sign
from transactor.server.worker.adapters import Adapter, OutsideCall

NOW = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)
EXCHANGE = ExchangeId("exc_test")
OPERATOR_ID = PrincipalId("prn_operator")
SALT = Salt("5a" * 32)
LONGEST_CALL = timedelta(minutes=1)
SERVICE = fx.Service(can_look_up=True, recognises_repeats=True, longest_call=LONGEST_CALL)


@dataclass
class Agent:
    id: AgentId
    principal: PrincipalId
    key: PrivateKey
    mandate: Mandate | None
    revoked: bool = False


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

    def work(self, transaction: TransactionId, service: Adapter) -> Transaction:
        """Do what the worker does, until the deal has ended or is stuck."""
        while isinstance(state := self.deals[transaction], Committing):
            call = OutsideCall.for_step(state)
            if state.started_at is None:
                state = replace(state, started_at=self.now)
                self.deals[transaction] = state
                answer = service.send(call)
            else:
                answer = service.look_up(call)
            result = fx.after_answer(state, answer, service.service, self.now)
            if result is fx.Next.SEND_AGAIN:
                result = fx.after_answer(state, service.send(call), service.service, self.now)
            if isinstance(result, Decision):
                self.save(result)
            else:
                self.now += timedelta(seconds=fx.planned_call(state).wait_at_most_seconds / 20)
        return self.deals[transaction]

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
