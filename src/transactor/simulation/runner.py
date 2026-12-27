"""Runs the real exchange in one process, on a clock that jumps from one event to the next.

Everything random comes from the seed, and only one thing happens at a time. So the same agents
with the same seed produce exactly the same log.
"""

import heapq
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import count
from random import Random
from typing import Any, Protocol

from pydantic import JsonValue

from transactor.connector.agent import Agent
from transactor.connector.client import Client
from transactor.connector.home import Known
from transactor.connector.problems import ExchangeError
from transactor.connector.views import DealView
from transactor.core import effects as fx
from transactor.core.ledger import MAIN
from transactor.core.states import Stuck
from transactor.core.template import Template
from transactor.protocol.amounts import Amount
from transactor.protocol.api import (
    AgentInfo,
    ChangeAsset,
    Label,
    RequestId,
    RequestJoin,
)
from transactor.protocol.canonical import Salt
from transactor.protocol.changes import AddAgent
from transactor.protocol.envelope import Link
from transactor.protocol.ids import (
    AgentId,
    AssetName,
    ExchangeId,
    PrincipalId,
    RoleName,
    ServiceName,
    TemplateName,
)
from transactor.protocol.key_claims import claim_key
from transactor.server.exchange import Exchange
from transactor.server.library import Library
from transactor.server.operations import agreements, assets, catalog, effects, people
from transactor.server.storage import deals, jobs
from transactor.server.storage.database import Database
from transactor.server.worker.loop import Worker
from transactor.simulation.local import NOWHERE, MemoryRecords, Named, key_from, serve
from transactor.simulation.services import FakeService, Fault, find_out

START = datetime(2027, 1, 1, tzinfo=UTC)
EXCHANGE = ExchangeId("exc_simulation")
OPERATOR = PrincipalId("prn_operator")
_TICK = timedelta(milliseconds=1)
_LOOK_FOR_EXPIRED = timedelta(hours=1)
_OPERATOR_COMES_BY = timedelta(hours=12)
_AT_ONCE = 100


class Clock:
    """Moves a little each time someone looks, so no two things happen at the same moment."""

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        self.now += _TICK
        return self.now

    def move_to(self, time: datetime) -> None:
        self.now = max(self.now, time)


class Policy(Protocol):
    """What one agent wants. It can be a few rules, or ask a real model."""

    def act(self, me: "Participant") -> timedelta:
        """Do something now, and say how long to wait before looking again."""
        ...


@dataclass
class Participant:
    """One agent and its owner."""

    agent: Agent
    records: MemoryRecords
    policy: Policy
    random: Random
    clock: Clock
    refusals: Counter[str]
    _exchange: Exchange
    asked_owner: bool = False
    _requests: Iterator[int] = field(default_factory=lambda: count(1))

    @property
    def id(self) -> AgentId:
        return self.agent.me.id

    @property
    def principal(self) -> PrincipalId:
        return self.agent.me.principal

    def create(
        self,
        template: TemplateName,
        terms: dict[str, JsonValue],
        others: dict[RoleName, AgentId] | None = None,
        link: Link | None = None,
    ) -> DealView | None:
        request = self._request()
        return self.attempt(
            lambda: self.agent.create(request, template, terms, others or {}, link=link)
        )

    def attempt(self, action: Callable[[], DealView]) -> DealView | None:
        """None if the exchange refused, which is a normal thing to happen."""
        try:
            deal = action()
            self.asked_owner = self.asked_owner or deal.waiting_for_your_owner is not None
            return deal
        except ExchangeError as error:
            self.refusals[error.problem] += 1
            return None

    def issue(self, asset: AssetName, quantity: Amount) -> None:
        """The owner adds units of its own, such as new stock."""
        issue(self._exchange, self.principal, self._request(), asset, quantity)

    def _request(self) -> RequestId:
        return RequestId(f"r{next(self._requests)}")


@dataclass(order=True)
class _Event:
    at: datetime
    number: int
    act: Callable[[], timedelta | None] = field(compare=False)


class Simulation:
    def __init__(
        self,
        database: Database,
        templates: Iterable[Template[Any]],
        services: Iterable[ServiceName] = (),
        *,
        seed: int = 1,
        faults: dict[Fault, float] | None = None,
    ) -> None:
        """`faults` says how likely each one is for a call to an outside service."""
        self._seed = seed
        self._events: list[_Event] = []
        self._numbers = count()
        self.clock = Clock(START)
        self._end = START
        self.participants: list[Participant] = []
        self.refusals: Counter[str] = Counter()
        self.faults: Counter[Fault] = Counter()
        self.settled = 0
        """How many steps an operator had to clear up."""
        self.services = {
            name: FakeService(name, chance=self._chance(name, faults or {})) for name in services
        }
        secrets = self.random("exchange")
        self.exchange = Exchange(
            id=EXCHANGE,
            operator=OPERATOR,
            key=key_from(secrets.randbytes(32)),
            database=database,
            library=Library(templates, {name: f"simulation:{name}" for name in self.services}),
            clock=self.clock,
            random=secrets.randbytes,
            simulated=True,
        )
        catalog.publish(self.exchange)
        people.add_principal(self.exchange, "operator", operator=True)
        self._http = serve(self.exchange)
        self._worker = Worker(self.exchange, self.services, threads=1)
        self._owners = self.random("owners")
        self.every(_LOOK_FOR_EXPIRED, self._expire)
        self.every(_OPERATOR_COMES_BY, self._settle_stuck)

    def random(self, name: str) -> Random:
        """Everyone has their own, so that adding one agent does not change what others do."""
        return Random(f"{self._seed}/{name}")

    def every(self, interval: timedelta, act: Callable[[], None]) -> None:
        def repeat() -> timedelta:
            act()
            return interval

        self._add(self.clock.now + interval, repeat)

    def add(
        self, name: str, policy: Policy, mandate: dict[str, JsonValue], *, listed: bool = True
    ) -> Participant:
        """An owner and its agent join, just as they would at a real exchange."""
        exchange, random = self.exchange, self.random(f"agent/{name}")
        principal = people.add_principal(exchange, f"{name}-owner")
        key = key_from(random.randbytes(32))
        proof = claim_key(key, EXCHANGE, name, key.public)
        join = people.request_join(exchange, name, RequestJoin(key=key.public, proof=proof))
        me = people.register_agent(
            exchange, principal, AddAgent(code=join.code, name=Label(name), listed=listed)
        )
        people.give_mandate(exchange, me.id, mandate)
        records = MemoryRecords(key.public.id)
        agent = Agent(
            Client(self._http, NOWHERE, Named(name)),
            key,
            records,
            _known(exchange, me),
            me,
            new_salt=lambda: Salt(random.randbytes(32).hex()),
            clock=self.clock,
        )
        participant = Participant(
            agent, records, policy, random, self.clock, self.refusals, exchange
        )
        self.participants.append(participant)
        first = timedelta(seconds=random.uniform(0, 86_400))
        self._add(self.clock.now + first, lambda: _act(participant))
        return participant

    def give(self, owner: PrincipalId, asset: AssetName, quantity: Amount) -> None:
        """The operator issues units of its own, such as credits."""
        request = RequestId(f"op{next(self._numbers)}")
        issue(self.exchange, OPERATOR, request, asset, quantity, owner=owner)

    def run(self, duration: timedelta) -> None:
        """Can be called again to go on. Two short runs do the same as a long one."""
        self._end += duration
        end = self._end
        with self._http:  # Keeps one event loop instead of a new one for every request.
            while self._events and self._events[0].at <= end:
                event = heapq.heappop(self._events)
                self._work_until(event.at)
                again = event.act()
                if again is not None:
                    self._add(self.clock.now + max(again, _TICK), event.act)
            self._work_until(end)

    def _add(self, at: datetime, act: Callable[[], timedelta | None]) -> None:
        heapq.heappush(self._events, _Event(at, next(self._numbers), act))

    def _work_until(self, time: datetime) -> None:
        """What the worker does until then. Its own waiting times pass at once too."""
        while (due := self.exchange.database.run(jobs.next_due)) is not None and due <= time:
            self.clock.move_to(due)
            while self._worker.work_once():
                pass
        self.clock.move_to(time)

    def _chance(self, name: str, faults: dict[Fault, float]) -> Callable[[], Fault | None]:
        random = self.random(f"faults/{name}")

        def choose() -> Fault | None:
            number = random.random()
            for fault, likely in faults.items():
                number -= likely
                if number < 0:
                    self.faults[fault] += 1
                    return fault
            return None

        return choose

    def _expire(self) -> None:
        agreements.expire_due(self.exchange)
        for participant in self.participants:
            if participant.asked_owner:
                participant.asked_owner = False
                self._approve(participant.principal)

    def _approve(self, principal: PrincipalId) -> None:
        """The owner looks at what its agent may not sign alone, and approves most of it."""
        for waiting in people.waiting_deals(self.exchange, principal):
            if self._owners.random() < 0.8:  # noqa: PLR2004
                people.approve(self.exchange, principal, people.approval_of(waiting))

    def _settle_stuck(self) -> None:
        """The operator finds out what happened, and records it."""
        exchange = self.exchange
        stuck = exchange.database.run(lambda c: deals.with_state(c, "stuck", _AT_ONCE))
        for transaction, settle_from in stuck:
            state = exchange.database.run(lambda c, each=transaction: deals.load(c, each))
            if not isinstance(state, Stuck) or settle_from is None or settle_from > self.clock.now:
                continue
            truth = find_out(self.services[fx.planned_call(state).service], state)
            if truth is None:
                continue
            done = isinstance(truth, fx.Done)
            reference = truth.reference if isinstance(truth, fx.Done) else None
            step = str(fx.current_step(state))
            effects.settle(exchange, transaction, step, done=done, reference=reference)
            self.settled += 1

    def collect_receipts(self) -> None:
        """Of deals that ended since their parties last looked."""
        for participant in self.participants:
            participant.agent.collect_receipts()


def _act(participant: Participant) -> timedelta:
    participant.agent.collect_receipts()  # A real connector does this in the background.
    return participant.policy.act(participant)


def issue(
    exchange: Exchange,
    issuer: PrincipalId,
    request: RequestId,
    asset: AssetName,
    quantity: Amount,
    *,
    owner: PrincipalId | None = None,
) -> None:
    wanted = ChangeAsset(
        request=request, change="issue", asset=asset, quantity=quantity, account=MAIN, owner=owner
    )
    assets.change(exchange, issuer, wanted)


def _known(exchange: Exchange, me: AgentInfo) -> Known:
    return Known(
        exchange_url="simulation",
        exchange=exchange.id,
        exchange_key=exchange.key.public,
        login_issuer="simulation",
        login_client=me.id,
        agent=me,
    )
