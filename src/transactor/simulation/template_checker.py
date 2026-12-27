"""Tries a template in every situation that a deal can get into.

Give it one example of a deal. It works out what the parties need, then lets
each step fail, get lost or stay unclear, and checks that the deal always ends
completely or not at all.

def test_my_template() -> None:
    assert problems(Example(MyTemplate(), MyTerms(...))) == []
"""

from collections import deque
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import timedelta
from importlib import import_module
from typing import Any

from pydantic import JsonValue

from transactor.core import effects as fx
from transactor.core.deal import Deal
from transactor.core.decisions import Decision, Problem, Refused
from transactor.core.ledger import AccountId, AssetId, Balance, Hold, Issue
from transactor.core.mandates import Limit, Mandate, Period
from transactor.core.states import (
    Accepted,
    Cancelled,
    Committed,
    RolledBack,
    Stuck,
    Transaction,
)
from transactor.core.template import Template, TemplateError, Terms
from transactor.protocol import canonical
from transactor.protocol.amounts import ZERO, Amount
from transactor.protocol.envelope import LinkKind
from transactor.protocol.ids import (
    AgentId,
    Currency,
    MandateId,
    Name,
    PrincipalId,
    RoleName,
    TransactionId,
)
from transactor.protocol.keys import PrivateKey
from transactor.server.template_library import Library
from transactor.simulation import fake_services
from transactor.simulation.fake_services import FakeService, Fault
from transactor.simulation.memory_exchange import (
    NOW,
    SALT,
    SERVICE,
    Agent,
    Exchange,
    Result,
)

START = NOW
"""When the first deal of every example is drafted.

Use it for terms that contain a time.
"""

_PLENTY = Amount(10**29)
_MOST_REPEATS = 200
_DRAFTS = 20


@dataclass(frozen=True, slots=True)
class Example:
    """One deal to try a template with.

    Attributes:
        after: The deal that this one is linked to.
        later: How long after that deal this one is drafted.
        moves_nothing: Operations that move no money. All others must say what
            they move, or no limit would stop them, neither a mandate nor what
            an earlier deal left to give back.
    """

    template: Template[Any]
    terms: Terms
    after: "Example | None" = None
    later: timedelta = timedelta()
    moves_nothing: tuple[Name, ...] = ()


@dataclass(frozen=True, slots=True)
class Trial:
    """How one situation ended.

    Attributes:
        name: The situation.
        problem: None if all went as it should.
    """

    name: str
    problem: str | None


def find_examples(place: str) -> list[Example]:
    """From `package.module:NAME`, or all that `package.module` contains."""
    module_name, _, name = place.partition(":")
    module = import_module(module_name)
    if name:
        found = [getattr(module, name, None)]
    else:
        found = [
            each for each in vars(module).values() if isinstance(each, Example)
        ]
    examples = [each for each in found if isinstance(each, Example)]
    if not examples:
        raise ValueError(f"there is no Example at {place}")
    return examples


def problems(example: Example) -> list[str]:
    """What is wrong with the template, or nothing at all."""
    return [
        f"{trial.name}: {trial.problem}"
        for trial in try_out(example)
        if trial.problem
    ]


def try_out(example: Example) -> Iterator[Trial]:
    """Every situation once. Each starts afresh."""
    first = _run("The example can be drafted", lambda: _check_draft(example))
    yield first
    if first.problem is not None:
        return
    deal = _Rehearsal(example).deal
    situations = [
        ("Every call says what it moves", lambda: _check_moves(example, deal)),
        *_agreeing(example, deal),
        *_calling(example, deal),
        *_undoing(example, deal),
    ]
    if example.template.continues is LinkKind.REVERSES:
        situations.append(
            (
                "It is repeated until nothing is left",
                lambda: _give_back_too_much(example),
            )
        )
    if example.after is not None:
        situations.append(
            (
                "The services gave no references for the deal before",
                lambda: _unnamed(example),
            )
        )
    for name, situation in situations:
        yield _run(name, situation)


type _Situation = tuple[str, Callable[[], None]]


class _WrongError(Exception):
    """The deal did not end as it should."""


def _run(name: str, situation: Callable[[], None]) -> Trial:
    try:
        situation()
    except Exception as error:  # noqa: BLE001 - a template can fail in any way.
        kind = (
            ""
            if isinstance(error, _WrongError)
            else f"{type(error).__name__}: "
        )
        return Trial(name, f"{kind}{error}")
    return Trial(name, None)


def _check_draft(example: Example) -> None:
    kind = example.template.terms
    if (
        kind.model_validate_json(canonical.canonical_json(example.terms))
        != example.terms
    ):
        raise _WrongError("the terms change when they are sent as JSON")
    kind.model_json_schema()
    Library(
        [example.template],
        dict.fromkeys(example.template.services, "rehearsal"),
    )
    first = _Rehearsal(example).deal
    if any(_Rehearsal(example).deal != first for _ in range(_DRAFTS)):
        raise _WrongError("the same terms gave two different deals")


def _check_moves(example: Example, deal: Deal) -> None:
    for call in deal.plan.calls:
        if not call.moves and call.operation not in example.moves_nothing:
            raise _WrongError(
                f"{call.service} {call.operation} does not say what it moves."
                " If it moves no "
                f'money, add "{call.operation}" to the example\'s moves_nothing'
            )


def _unnamed(example: Example) -> None:
    """A service can leave the reference out.

    So can an operator who settles a step.
    """
    try:
        deal = _Rehearsal(example, gives_references=False).deal
    except TemplateError:
        return  # The template noticed, and says so.
    for call in deal.plan.calls:
        if _has_gap(call.request):
            raise _WrongError(
                f"{call.service} {call.operation} is sent with an empty value. "
                "Raise a TemplateError if a reference is None"
            )


def _has_gap(value: JsonValue) -> bool:
    if isinstance(value, dict):
        return any(_has_gap(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_gap(item) for item in value)
    return value is None


def _agreeing(example: Example, deal: Deal) -> Iterator[_Situation]:
    """Everything that can happen before an outside service is called."""
    yield "Everything goes well", lambda: _Rehearsal(example).must_commit()
    for party in deal.envelope.parties:
        yield (
            f"The {party.role} withdraws after everyone accepted",
            lambda role=party.role: _withdraw(example, role),
        )
        if any(money.amount for money in deal.plan.committed_by(party.agent)):
            yield (
                f"The mandate of the {party.role} is too small",
                lambda role=party.role: _too_small(example, role),
            )
    yield "The deadline passes before the commit", lambda: _too_late(example)
    for number, hold in enumerate(deal.plan.holds):
        yield (
            f"Another deal takes the {hold.quantity} {hold.asset.name} first",
            lambda n=number: _taken(example, n),
        )


def _calling(example: Example, deal: Deal) -> Iterator[_Situation]:
    for number, call in enumerate(deal.plan.calls):
        step = f"Step {number + 1} ({call.service} {call.operation})"
        for says, fault in (
            ("gets lost on the way", Fault.LOSE_CALL),
            ("loses its answer", Fault.LOSE_ANSWER),
            ("takes its time", Fault.TAKE_TIME),
        ):
            faults = [*_fine(number), fault]
            yield (
                f"{step} {says}",
                lambda f=faults: _Rehearsal(example, f).must_commit(),
            )
        failing = [*_fine(number), Fault.FAIL]
        yield (
            f"{step} fails",
            lambda f=failing: _Rehearsal(example, f).must_undo(),
        )
        done, lost = (
            [*_fine(number), Fault.LOSE_ANSWER],
            [*_fine(number), Fault.LOSE_CALL],
        )
        yield (
            f"{step} is unclear, and an operator finds that it happened",
            lambda f=done: _Rehearsal(example, f, unclear=True).must_commit(),
        )
        yield (
            f"{step} is unclear, and an operator finds that it did not happen",
            lambda f=lost: _Rehearsal(example, f, unclear=True).must_undo(),
        )


def _undoing(example: Example, deal: Deal) -> Iterator[_Situation]:
    """The last step fails, then undoing an earlier one goes wrong."""
    last = len(deal.plan.calls) - 1
    for number in range(last):
        undo = f"The last step fails, and undoing step {number + 1}"
        before = [*_fine(last), Fault.FAIL, *_fine(last - 1 - number)]
        for says, fault in (
            ("gets lost on the way", Fault.LOSE_CALL),
            ("loses its answer", Fault.LOSE_ANSWER),
            ("takes its time", Fault.TAKE_TIME),
        ):
            faults = [*before, fault]
            yield (
                f"{undo} {says}",
                lambda f=faults: _Rehearsal(example, f).must_undo(),
            )
        yield (
            f"{undo} fails, so an operator does it by hand",
            lambda f=[*before, Fault.FAIL]: _Rehearsal(example, f).must_undo(),
        )
        yield (
            f"{undo} is unclear until an operator helps",
            lambda f=[*before, Fault.LOSE_ANSWER]: _Rehearsal(
                example, f, unclear=True
            ).must_undo(),
        )


def _fine(calls: int) -> list[Fault | None]:
    return [None] * calls


def _withdraw(example: Example, role: RoleName) -> None:
    trial = _Rehearsal(example)
    trial.agree()
    trial.must_cancel(
        trial.exchange.withdraw(trial.transaction, trial.agents[role])
    )


def _too_small(example: Example, role: RoleName) -> None:
    trial = _Rehearsal(example)
    trial.give_mandate(role, per_deal=ZERO)
    for party in trial.deal.envelope.parties:
        result = trial.sign(party.role)
        if party.role == role:
            if result != Refused(Problem.MANDATE):
                raise _WrongError(
                    f"the mandate was not respected: {_say(result)}"
                )
            return


def _too_late(example: Example) -> None:
    trial = _Rehearsal(example)
    trial.agree()
    trial.exchange.now = trial.deal.envelope.expires_at
    trial.must_cancel(trial.commit())


def _taken(example: Example, number: int) -> None:
    trial = _Rehearsal(example)
    trial.agree()
    hold, exchange = trial.deal.plan.holds[number], trial.exchange
    free = exchange.ledger.balance(hold.source, hold.asset).available
    exchange.ledger = exchange.ledger.apply(
        [Hold(hold.asset, hold.source, free)]
    )
    trial.before = trial.balances()
    trial.must_cancel(trial.commit())


def _give_back_too_much(example: Example) -> None:
    trial = _Rehearsal(example)
    for _ in range(_MOST_REPEATS):
        if not trial.goes_through():
            return
        trial.draft()
    raise _WrongError(
        "it can be repeated without end. Does every call say what it moves?"
    )


class _Rehearsal:
    """One deal on an exchange of its own.

    The parties have exactly what they need.
    """

    def __init__(
        self,
        example: Example,
        faults: Sequence[Fault | None] = (),
        *,
        unclear: bool = False,
        gives_references: bool = True,
    ) -> None:
        self.exchange = Exchange()
        self.agents: dict[RoleName, Agent] = {}
        self._example = example
        self._gives_references = gives_references
        self._linked = (
            None if example.after is None else self._carry_out(example.after)
        )
        self.exchange.now += example.later
        abilities = fx.Service(
            can_look_up=not unclear,
            recognises_repeats=True,
            longest_call=SERVICE.longest_call,
        )
        self.service = FakeService("service", abilities, deque(faults))
        self.draft()

    def draft(self) -> None:
        self.transaction = self._draft(self._example, self._linked)
        self.deal = self.exchange.deals[self.transaction].deal
        self.before = self.balances()

    def agree(self) -> None:
        for party in self.deal.envelope.parties:
            result = self.sign(party.role)
            if not isinstance(result, Decision) or isinstance(
                result.state, Cancelled
            ):
                raise _WrongError(
                    f"the {party.role} could not sign: {_say(result)}"
                )

    def sign(self, role: RoleName) -> Result:
        """The initiator proposes and the others accept."""
        first = role == self.deal.envelope.parties[0].role
        action = self.exchange.propose if first else self.exchange.accept
        return action(self.transaction, self.agents[role])

    def commit(self) -> Result:
        return self.exchange.commit(
            self.transaction, self.agents[self.deal.envelope.parties[0].role]
        )

    def goes_through(self) -> bool:
        """Whether the whole deal can still be done."""
        for party in self.deal.envelope.parties:
            if not isinstance(self.sign(party.role), Decision):
                return False
        if not isinstance(self.exchange.deals[self.transaction], Accepted):
            return False
        self.commit()
        return isinstance(self.finish(), Committed)

    def must_commit(self) -> None:
        self.agree()
        self.commit()
        end = self.finish()
        if not isinstance(end, Committed):
            raise _WrongError(
                f"it should have been committed, but it is {_name(end)}"
            )
        self._check_calls(taken_back=False)
        if any(balance.held != ZERO for balance in self.balances().values()):
            raise _WrongError("some units are still reserved")

    def must_undo(self) -> None:
        self.agree()
        self.commit()
        end = self.finish()
        if not isinstance(end, RolledBack):
            raise _WrongError(
                f"it should have been rolled back, but it is {_name(end)}"
            )
        self._check_calls(taken_back=True)
        self._nothing_moved()

    def must_cancel(self, result: Result) -> None:
        if not isinstance(result, Decision) or not isinstance(
            result.state, Cancelled
        ):
            raise _WrongError(f"it should have been cancelled: {_say(result)}")
        if self.service.happened:
            raise _WrongError("an outside service was called")
        self._nothing_moved()

    def finish(self) -> Transaction:
        """Let the worker go on.

        If it gets stuck, an operator finds out what happened.
        """
        while True:
            state = self.exchange.work(self.transaction, self.service)
            if not isinstance(state, Stuck):
                return state
            self.exchange.now = max(self.exchange.now, state.settle_from)
            truth = fake_services.find_out(self.service, state)
            result = fx.settle(
                state,
                done=isinstance(truth, fx.Done),
                now=self.exchange.now,
                reference=(
                    truth.reference if isinstance(truth, fx.Done) else None
                ),
            )
            if isinstance(result, Refused):
                raise _WrongError(
                    f"an operator could not help: {result.problem}"
                )
            self.exchange.save(result)

    def balances(self) -> dict[tuple[AccountId, AssetId], Balance]:
        """Without the empty accounts."""
        return {
            at: held
            for at, held in self.exchange.ledger.balances.items()
            if held.total
        }

    def _nothing_moved(self) -> None:
        if self.balances() != self.before:
            raise _WrongError("the balances are not what they were before")

    def _check_calls(self, *, taken_back: bool) -> None:
        happened = self.service.happened
        keys = [call.key for call in happened]
        if len(set(keys)) != len(keys):
            raise _WrongError("an outside service did the same thing twice")
        done = {call.key for call in happened if call.undo is None}
        undone = {call.undo.key for call in happened if call.undo is not None}
        if undone != (done if taken_back else set()):
            raise _WrongError(
                "not everything was taken back"
                if taken_back
                else "it was undone"
            )

    def _carry_out(self, example: Example) -> TransactionId:
        """The deal that the example is linked to."""
        linked = (
            None if example.after is None else self._carry_out(example.after)
        )
        self.exchange.now += example.later
        self.transaction = self._draft(example, linked)
        self.deal = self.exchange.deals[self.transaction].deal
        self.service = FakeService(
            "service", gives_references=self._gives_references
        )
        if not self.goes_through():
            raise _WrongError(
                f"the {example.template.name} before it could not be committed"
            )
        return self.transaction

    def _draft(
        self, example: Example, linked: TransactionId | None
    ) -> TransactionId:
        template = example.template
        roles = (template.initiator, *template.others)
        kind = template.continues or LinkKind.FOLLOWS
        transaction = self.exchange.draft(
            template,
            example.terms,
            *(self._agent(role) for role in roles),
            link=None if linked is None else (kind, linked),
        )
        self._supply(self.exchange.deals[transaction].deal)
        for party in self.exchange.deals[transaction].deal.envelope.parties:
            self._mandate(self.exchange.deals[transaction].deal, party.role)
        return transaction

    def _agent(self, role: RoleName) -> Agent:
        if role not in self.agents:
            name = f"rehearsal{len(self.agents) + 1}"
            agent = Agent(
                AgentId(f"agt_{name}"),
                PrincipalId(f"prn_{name}"),
                PrivateKey.generate(),
                None,
            )
            self.agents[role] = self.exchange.join(agent)
        return self.agents[role]

    def _supply(self, deal: Deal) -> None:
        """Give every party the units that the deal takes from it."""
        needed: dict[tuple[AccountId, AssetId], Amount] = {}
        for hold in deal.plan.holds:
            if isinstance(hold.source.owner, PrincipalId):
                at = (hold.source, hold.asset)
                needed[at] = needed.get(at, ZERO) + hold.quantity
        for condition in deal.plan.conditions:
            at = (condition.account, condition.asset)
            needed[at] = max(needed.get(at, ZERO), condition.at_least)
        for (account, asset), quantity in needed.items():
            has = self.exchange.ledger.balance(account, asset).available
            if has < quantity:
                more = Issue(asset, account, quantity - has)
                self.exchange.ledger = self.exchange.ledger.apply([more])

    def give_mandate(self, role: RoleName, *, per_deal: Amount) -> None:
        self._mandate(self.deal, role, per_deal=per_deal)

    def _mandate(
        self, deal: Deal, role: RoleName, per_deal: Amount | None = None
    ) -> None:
        """Allows this deal, up to exactly what the role commits."""
        agent = self.agents[role]
        totals: dict[Currency, Amount] = {}
        for money in deal.plan.committed_by(agent.id):
            totals[money.currency] = (
                totals.get(money.currency, ZERO) + money.amount
            )
        agent.mandate = Mandate(
            id=MandateId("mnd_rehearsal"),
            principal=agent.principal,
            agent=agent.id,
            templates=(deal.envelope.template.name,),
            limits=tuple(
                Limit(
                    currency=currency,
                    per_deal=total if per_deal is None else per_deal,
                    per_period=_PLENTY,
                )
                for currency, total in totals.items()
            ),
            period=Period.MONTH,
            expires_at=self.exchange.now + timedelta(days=3650),
            salt=SALT,
        )


def _say(result: Result) -> str:
    match result:
        case Refused(problem=problem):
            return str(problem)
        case Decision(state=Cancelled(reason=reason)):
            return f"cancelled, {reason}"
        case Decision(state=state):
            return _name(state)
        case _:
            return "it waits for an approval"


def _name(state: Transaction) -> str:
    reason = f" ({state.reason})" if isinstance(state, Cancelled) else ""
    return f"{type(state).__name__}{reason}"
