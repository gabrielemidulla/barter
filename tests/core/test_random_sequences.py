"""Random actions by random agents, with crashes and lost messages.

Replies get lost and requests arrive late.
Whatever happens, the promises in `check_promises` must hold after every step.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
import json
from typing import Any

from hypothesis import HealthCheck, settings
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    precondition,
    rule,
    run_state_machine_as_test,
)
import hypothesis.strategies as st
import pytest

from barter.core import calls as fx
from barter.core import transitions
from barter.core.decisions import Decision, Problem, Refused
from barter.core.ledger import AccountId, AssetId
from barter.core.states import (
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
from barter.core.template import Template, TemplateError
from barter.protocol import receipts
from barter.protocol.amounts import ZERO, Amount
from barter.protocol.canonical import Digest
from barter.protocol.envelope import LinkKind
from barter.protocol.ids import TransactionId
from barter.protocol.receipts import Outcome
from barter.simulation.template_check import memory_exchange
from tests import helpers
from tests.helpers import (
    BUDGET,
    BUYER,
    CREDITS,
    OPERATOR_ID,
    SELLER,
    SENSOR,
    SERVICE,
    Agent,
    Exchange,
    PaidWork,
    PurchaseOrder,
    Refund,
    UnlockTerms,
    UnlockWork,
    WorkTerms,
)

ALLOWED: dict[type, set[type]] = {
    Draft: {Proposed, Accepted, Cancelled},
    Proposed: {Proposed, Accepted, Cancelled},
    Accepted: {Committing, Committed, Cancelled},
    Committing: {Committing, Committed, RolledBack, Stuck},
    Stuck: {Committing, Committed, RolledBack},
    Committed: set(),
    Cancelled: set(),
    RolledBack: set(),
}


draws = st.integers(0, 99)
steps = st.sampled_from([1, 2, 3, 3, 3])
PAIRS = [(0, 1), (1, 0), (0, 2), (2, 0), (1, 2), (2, 1)]


class SellerUnlocks(UnlockWork):
    """Lets a seller try to take escrow alone, as itself."""

    initiator = SELLER


@dataclass
class OutsideService:
    """An honest service on a bad network.

    It recognises repeats by their key.
    """

    results: dict[Digest, bool] = field(default_factory=dict[Digest, bool])
    in_flight: dict[Digest, bool] = field(default_factory=dict[Digest, bool])
    times_done: Counter[Digest] = field(default_factory=Counter[Digest])

    def receive(self, key: Digest, *, works: bool) -> bool:
        if key not in self.results:
            self.results[key] = works
            self.times_done[key] += works
        return self.results[key]


def exists(
    *kinds: type[Transaction], template: type[Template[Any]] | None = None
) -> Callable[["Deals"], bool]:
    """Only try a step when there is a deal it can work on."""
    return lambda machine: (
        machine.pick(0, *kinds, template=template) is not None
    )


class Deals(RuleBasedStateMachine):
    @initialize()
    def start(self) -> None:
        self.exchange = Exchange()
        self.service = OutsideService()
        self.history: dict[TransactionId, Transaction] = {}
        self.agents = [
            self.exchange.join(helpers.make_agent(name))
            for name in ("a", "b", "c")
        ]
        for agent in self.agents:
            self.exchange.give(agent.principal, agent.principal, BUDGET, "4000")
            self.exchange.give(agent.principal, agent.principal, SENSOR, "60")
            self.exchange.give(agent.principal, OPERATOR_ID, CREDITS, "300")
        self.verified: set[TransactionId] = set()
        # Start with finished deals, so refunds and escrow are tried from the
        # first step.
        self.buy(pair=0, quantity=20, price=20, steps=3)
        self.work(draw=0, steps=[(True, "fine"), (True, "fine")])
        self.hire(pair=0, count=100, steps=3)

    # Helpers

    def pick[S: Transaction](
        self,
        draw: int,
        *kinds: type[S],
        template: type[Template[Any]] | None = None,
    ) -> S | None:
        found = [
            state
            for state in self.exchange.deals.values()
            if isinstance(state, kinds)
            and (
                template is None
                or state.deal.envelope.template.name == template.name
            )
        ]
        return found[draw % len(found)] if found else None

    def two_agents(self, draw: int) -> tuple[Agent, Agent]:
        first, second = PAIRS[draw % len(PAIRS)]
        return self.agents[first], self.agents[second]

    def party(self, state: Transaction, draw: int) -> Agent:
        parties = state.deal.envelope.parties
        return self.exchange.agents[parties[draw % len(parties)].agent]

    def advance(self, transaction: TransactionId, steps: int) -> None:
        """Take up to this many steps: propose, accept, commit.

        Any of them can be refused.
        """
        for _ in range(steps):
            match self.exchange.deals[transaction]:
                case Draft() as state:
                    self.exchange.propose(transaction, self.party(state, 0))
                case Proposed() as state:
                    self.exchange.accept(transaction, self.party(state, 1))
                case Accepted() as state:
                    self.exchange.commit(transaction, self.party(state, 0))
                case _:
                    return

    # Agents

    @rule(
        pair=draws,
        quantity=st.integers(1, 40),
        price=st.integers(1, 40),
        steps=steps,
    )
    def buy(self, pair: int, quantity: int, price: int, steps: int) -> None:
        terms = helpers.order(str(quantity), str(price))
        self.advance(
            self.exchange.draft(PurchaseOrder(), terms, *self.two_agents(pair)),
            steps,
        )

    @rule(pair=draws, count=st.integers(1, 200), steps=steps)
    def hire(self, pair: int, count: int, steps: int) -> None:
        deadline = self.exchange.now + timedelta(hours=1)
        terms = WorkTerms(credits=Amount(count), deadline=deadline)
        self.advance(
            self.exchange.draft(PaidWork(), terms, *self.two_agents(pair)),
            steps,
        )

    @precondition(exists(Committed, template=PurchaseOrder))
    @rule(
        draw=draws,
        quantity=st.integers(0, 40),
        percent=st.integers(0, 110),
        steps=steps,
    )
    def give_back(
        self, draw: int, quantity: int, percent: int, steps: int
    ) -> None:
        state = self.pick(draw, Committed, template=PurchaseOrder)
        if state is None:
            return
        paid = state.deal.plan.committed_by(self.party(state, 0).id)[
            helpers.EUR
        ].value
        amount = int(paid) * percent // 100
        if not quantity and not amount:
            return
        terms = helpers.giving_back(str(quantity), str(amount))
        link = (LinkKind.REVERSES, state.deal.envelope.transaction)
        seller, buyer = self.party(state, 1), self.party(state, 0)
        self.advance(
            self.exchange.draft(Refund(), terms, seller, buyer, link=link),
            steps,
        )

    @precondition(exists(Committed, template=PaidWork))
    @rule(
        draw=draws,
        percent=st.integers(1, 110),
        who=st.integers(0, 2),
        back=st.booleans(),
    )
    def unlock(self, draw: int, percent: int, who: int, back: bool) -> None:
        state = self.pick(draw, Committed, template=PaidWork)
        if state is None:
            return
        locked = state.deal.plan.moves[0].quantity.value
        count = Amount(max(1, int(locked) * percent // 100))
        terms = UnlockTerms(credits=count, to=BUYER if back else SELLER)
        link = (LinkKind.FOLLOWS, state.deal.envelope.transaction)
        template = SellerUnlocks() if who == 1 else UnlockWork()
        if self.agents[who].id not in state.deal.envelope.agents:
            with pytest.raises(TemplateError):
                self.exchange.draft(
                    template, terms, self.agents[who], link=link
                )
            return
        self.advance(
            self.exchange.draft(template, terms, self.agents[who], link=link), 3
        )

    @rule(draw=draws, quantity=st.integers(1, 40), steps=steps)
    def offer_something_else(
        self, draw: int, quantity: int, steps: int
    ) -> None:
        state = self.pick(
            draw,
            Proposed,
            Accepted,
            Cancelled,
            Committing,
            Committed,
            template=PurchaseOrder,
        )
        if state is None:
            return
        link = (LinkKind.REPLACES, state.deal.envelope.transaction)
        parties = self.party(state, 0), self.party(state, 1)
        deal = self.exchange.draft(
            PurchaseOrder(), helpers.order(str(quantity)), *parties, link=link
        )
        self.advance(deal, steps)

    @precondition(exists(Draft, Proposed, Accepted))
    @rule(draw=draws, steps=steps)
    def continue_a_deal(self, draw: int, steps: int) -> None:
        if state := self.pick(draw, Draft, Proposed, Accepted):
            self.advance(state.deal.envelope.transaction, steps)

    @precondition(exists(Draft, Proposed, Accepted))
    @rule(draw=draws, who=st.integers(0, 2))
    def someone_else_tries(self, draw: int, who: int) -> None:
        agent = self.agents[who]
        match self.pick(draw, Draft, Proposed, Accepted):
            case Draft(deal=deal):
                self.exchange.propose(deal.envelope.transaction, agent)
            case Proposed(deal=deal):
                self.exchange.accept(deal.envelope.transaction, agent)
            case Accepted(deal=deal):
                self.exchange.commit(deal.envelope.transaction, agent)
            case None:
                pass

    @precondition(exists(Proposed, Accepted))
    @rule(draw=draws, who=st.integers(0, 2), reject=st.booleans())
    def back_out(self, draw: int, who: int, reject: bool) -> None:
        if state := self.pick(draw, Proposed, Accepted):
            transaction, agent = (
                state.deal.envelope.transaction,
                self.agents[who],
            )
            if reject and isinstance(state, Proposed):
                self.exchange.reject(transaction, agent)
            else:
                self.exchange.withdraw(transaction, agent)

    # Time

    @rule(minutes=st.sampled_from([1, 1, 5, 5, 45, 45, 1500]))
    def time_passes(self, minutes: int) -> None:
        self.exchange.now += timedelta(minutes=minutes)
        for state in list(self.exchange.deals.values()):
            if isinstance(
                state, Draft | Proposed | Accepted
            ) and state.deal.expired(self.exchange.now):
                self.exchange.save(
                    transitions.cancel(
                        state, Problem.EXPIRED, self.exchange.now
                    )
                )

    # The worker and the outside service

    @precondition(exists(Committing))
    @rule(
        draw=draws,
        steps=st.lists(
            st.tuples(
                st.sampled_from([True, True, True, False]),
                st.sampled_from(
                    [
                        "fine",
                        "fine",
                        "fine",
                        "reply lost",
                        "request late",
                        "crash",
                    ]
                ),
            ),
            min_size=2,
            max_size=8,
        ),
    )
    def work(self, draw: int, steps: list[tuple[bool, str]]) -> None:
        if state := self.pick(draw, Committing):
            for works, network in steps:
                self._work(
                    state.deal.envelope.transaction,
                    works=works,
                    network=network,
                )

    def _work(
        self, transaction: TransactionId, *, works: bool, network: str
    ) -> None:
        """One step: send, or look up if it was already sent."""
        state = self.exchange.deals[transaction]
        if not isinstance(state, Committing):
            return
        key = fx.repeat_key(state.deal.envelope, fx.current_step(state))
        result = fx.start_step(state, self.exchange.now)
        if isinstance(result, Decision):
            self.exchange.save(result)
            if network == "crash":
                return
            answer = self._send(key, works=works, network=network)
        else:
            answer = self._look_up(key)
        self._handle(state.deal.envelope.transaction, key, answer, works=works)

    def _send(self, key: Digest, *, works: bool, network: str) -> fx.Answer:
        if network in {"request late", "crash"}:
            self.service.in_flight.setdefault(key, works)
            return fx.Unknown()
        done = self.service.receive(key, works=works)
        if network == "reply lost":
            return fx.Unknown()
        return fx.Done(str(key)[:8]) if done else fx.Failed()

    def _look_up(self, key: Digest) -> fx.Answer:
        if key not in self.service.results:
            return fx.NotFound()
        return (
            fx.Done(str(key)[:8]) if self.service.results[key] else fx.Failed()
        )

    def _handle(
        self,
        transaction: TransactionId,
        key: Digest,
        answer: fx.Answer,
        *,
        works: bool,
    ) -> None:
        state = self.exchange.deals[transaction]
        assert isinstance(state, Committing)
        result = fx.after_answer(state, answer, SERVICE, self.exchange.now)
        if isinstance(result, Decision):
            self.exchange.save(result)
        elif result is fx.Next.SEND_AGAIN:
            self.service.receive(key, works=works)

    @precondition(lambda self: bool(self.service.in_flight))
    @rule()
    def late_requests_arrive(self) -> None:
        for key, works in self.service.in_flight.items():
            self.service.receive(key, works=works)
        self.service.in_flight.clear()

    @precondition(exists(Stuck))
    @rule(draw=draws)
    def operator_settles(self, draw: int) -> None:
        """The operator waits for late requests.

        Then it records what really happened.
        """
        state = self.pick(draw, Stuck)
        if state is None:
            return
        self.exchange.now = max(self.exchange.now, state.settle_from)
        self.late_requests_arrive()
        key = fx.repeat_key(state.deal.envelope, fx.current_step(state))
        if fx.current_step(state).undo and not self.service.results.get(key):
            # The operator refunds it by hand.
            self.service.results[key] = True
            self.service.times_done[key] += 1
        done = self.service.results.setdefault(key, False)
        result = fx.settle(state, done=done, now=self.exchange.now)
        assert not isinstance(result, Refused)
        self.exchange.save(result)

    @precondition(exists(Stuck))
    @rule(draw=draws)
    def operator_asks_again(self, draw: int) -> None:
        if state := self.pick(draw, Stuck):
            self.exchange.save(fx.ask_again(state, self.exchange.now))

    # The promises

    @invariant()
    def check_promises(self) -> None:
        if not hasattr(self, "exchange"):
            return
        self._only_allowed_steps()
        self._nothing_appears_or_disappears()
        self._holds_belong_to_committing_deals()
        self._limits_are_kept()
        self._outside_actions_match_the_outcome()
        self._refunds_never_exceed_the_original()
        self._one_live_replacement()
        self._escrow_follows_its_rules()
        self._receipts_verify()

    def _only_allowed_steps(self) -> None:
        for transaction, state in self.exchange.deals.items():
            before = self.history.get(transaction)
            if before is not None and before != state:
                # Two saves can happen in one rule, so allow one step in
                # between.
                direct = ALLOWED[type(before)]
                assert type(state) in direct.union(
                    *(ALLOWED[kind] for kind in direct)
                )
        self.history = dict(self.exchange.deals)

    def _nothing_appears_or_disappears(self) -> None:
        totals: dict[AssetId, Amount] = {}
        for (_, asset), balance in self.exchange.ledger.balances.items():
            totals[asset] = totals.get(asset, ZERO) + balance.total
            assert balance.held <= balance.total
        assert totals == self.exchange.ledger.issued

    def _holds_belong_to_committing_deals(self) -> None:
        expected: dict[tuple[AccountId, AssetId], Amount] = {}
        for state in self.exchange.deals.values():
            if isinstance(state, Committing | Stuck):
                for hold in state.deal.plan.moves:
                    key = (hold.source, hold.asset)
                    expected[key] = expected.get(key, ZERO) + hold.quantity
        balances = self.exchange.ledger.balances
        assert {
            key: b.held for key, b in balances.items() if b.held
        } == expected

    def _limits_are_kept(self) -> None:
        for agent in self.agents:
            assert agent.mandate is not None
            limit = agent.mandate.limits[0]
            spent: Counter[object] = Counter()
            for state in self.exchange.deals.values():
                signed_at = memory_exchange.first_signature(state, agent.id)
                if signed_at is None or isinstance(
                    state, Cancelled | RolledBack
                ):
                    continue
                period = agent.mandate.period.start(signed_at)
                committed = state.deal.plan.committed_by(agent.id)
                for asset, amount in committed.items():
                    spent[period, asset] += int(amount.value)
            assert all(
                total <= limit.per_period.value for total in spent.values()
            )

    def _outside_actions_match_the_outcome(self) -> None:
        assert all(times <= 1 for times in self.service.times_done.values())
        for state in self.exchange.deals.values():
            if not isinstance(state, Committed | RolledBack):
                continue
            for call in range(len(state.deal.plan.calls)):
                happened = self.service.times_done[
                    self._key(state, call, undo=False)
                ]
                undone = self.service.times_done[
                    self._key(state, call, undo=True)
                ]
                assert happened - undone == isinstance(state, Committed)

    def _key(
        self, state: Committed | RolledBack, call: int, *, undo: bool
    ) -> Digest:
        forward = tuple(
            r for r in state.results if not r.undo and r.call < call
        )
        committing = Committing(state.deal, state.signatures, results=forward)
        if undo:
            done = tuple(
                r for r in state.results if not r.undo and r.call <= call
            )
            if not done or not done[-1].done or len(done) <= call:
                return Digest("0" * 64)
            committing = replace(
                committing, results=done, direction=fx.Direction.UNDOING
            )
        return fx.repeat_key(
            committing.deal.envelope, fx.current_step(committing)
        )

    def _refunds_never_exceed_the_original(self) -> None:
        for original in self.exchange.deals.values():
            if not isinstance(original, Committed):
                continue
            moved = original.deal.plan.moved()
            returned: dict[object, Amount] = {}
            for state in self.exchange.deals.values():
                link = state.deal.envelope.link
                if (
                    isinstance(state, Committing | Stuck | Committed)
                    and link is not None
                    and link.kind is LinkKind.REVERSES
                    and link.transaction == original.deal.envelope.transaction
                ):
                    for thing, quantity in state.deal.plan.moved().items():
                        returned[thing] = returned.get(thing, ZERO) + quantity
                        assert returned[thing] <= moved[thing]

    def _one_live_replacement(self) -> None:
        """Nobody can end up buying twice because an offer was replaced."""
        bought = Committing | Stuck | Committed
        live: Counter[TransactionId] = Counter()
        for state in self.exchange.deals.values():
            link = state.deal.envelope.link
            if link is None or link.kind is not LinkKind.REPLACES:
                continue
            live[link.transaction] += isinstance(
                state, Proposed | Accepted | bought
            )
            if isinstance(state, bought):
                assert not isinstance(
                    self.exchange.deals[link.transaction], bought
                )
        assert all(count <= 1 for count in live.values())

    def _escrow_follows_its_rules(self) -> None:
        """Only the buyer can release it.

        It only takes it back after the deadline.
        """
        for state in self.exchange.deals.values():
            link = state.deal.envelope.link
            holds = state.deal.plan.moves
            if not isinstance(state, Committed) or not holds:
                continue
            if not isinstance(holds[0].source.owner, TransactionId):
                continue
            assert link is not None
            work = self.exchange.deals[link.transaction]
            buyer = work.deal.envelope.parties[0]
            assert state.deal.envelope.initiator == buyer.agent
            if state.deal.plan.moves[0].target.owner == buyer.principal:
                terms = WorkTerms.model_validate_json(
                    json.dumps(work.deal.content.terms)
                )
                assert state.ended_at >= terms.deadline

    def _receipts_verify(self) -> None:
        outcomes = {
            Committed: Outcome.COMMITTED,
            Cancelled: Outcome.CANCELLED,
            RolledBack: Outcome.ROLLED_BACK,
        }
        for transaction, state in self.exchange.deals.items():
            if transaction in self.verified:
                continue
            if (
                isinstance(state, Committed | Cancelled | RolledBack)
                and state.signatures
            ):
                self.verified.add(transaction)
                token = self.exchange.receipts[transaction].token
                receipt = receipts.verify(
                    token, self.exchange.key.public, state.deal.content
                )
                assert receipt.outcome is outcomes[type(state)]


SETTINGS = settings(
    max_examples=50,
    stateful_step_count=50,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)


@pytest.mark.parametrize("part", range(4))
def test_random_sequences(part: int) -> None:
    """Four independent parts, so they can run at the same time."""
    del part
    run_state_machine_as_test(Deals, settings=SETTINGS)
