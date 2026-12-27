"""Runs the real exchange in one process.

Its clock jumps from one event to the next.

Everything random comes from the seed, and only one thing happens at a time. So
the same agents with the same seed produce exactly the same log.
"""

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cached_property
import heapq
from itertools import count
from random import Random
from typing import Any, Protocol

from opentelemetry import trace
from pydantic import JsonValue

from barter.connector.agent import Agent
from barter.connector.agent_folder import Known
from barter.connector.client import Client
from barter.connector.errors import ExchangeError
from barter.connector.toolbox import Toolbox
from barter.connector.views.deals import DealView
from barter.core import calls as fx
from barter.core.ledger import MAIN
from barter.core.states import Stuck
from barter.core.template import Template
from barter.protocol import key_claims
from barter.protocol.amounts import Amount
from barter.protocol.api import (
    AgentInfo,
    ChangeAsset,
    Label,
    RequestId,
    RequestJoin,
)
from barter.protocol.canonical import Digest, Salt
from barter.protocol.changes import AddAgent
from barter.protocol.envelope import Link
from barter.protocol.ids import (
    AgentId,
    AssetName,
    ExchangeId,
    PrincipalId,
    RoleName,
    ServiceName,
    TemplateName,
)
from barter.server.exchange import Exchange
from barter.server.operations import (
    agreements,
    assets,
    catalog,
    committing,
    people,
)
from barter.server.storage import deals, identity, jobs
from barter.server.storage.database import Database
from barter.server.template_library import Library
from barter.server.worker.loop import Worker
from barter.simulation import fake_services, in_process
from barter.simulation.fake_services import FakeService, Fault
from barter.simulation.in_process import NOWHERE, MemoryRecords, Named

START = datetime(2027, 1, 1, tzinfo=UTC)
EXCHANGE = ExchangeId("exc_simulation")
OPERATOR = PrincipalId("prn_operator")
_TICK = timedelta(milliseconds=1)
_LOOK_FOR_EXPIRED = timedelta(hours=1)
_OPERATOR_COMES_BY = timedelta(hours=12)
_AT_ONCE = 100
_tracer = trace.get_tracer("barter.simulation")


_NO_SERVICES: Mapping[ServiceName, Mapping[Fault, float]] = {}


class Clock:
    """Moves a little each time someone looks.

    This way, no two things happen at the same moment.

    Attributes:
        now: The current time. Reading it does not move the clock.
    """

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        """Moves one millisecond on and returns the new time."""
        self.now += _TICK
        return self.now

    def move_to(self, time: datetime) -> None:
        """Jumps to `time`. The clock never goes back."""
        self.now = max(self.now, time)


class Policy(Protocol):
    """Decides what one agent does.

    It can follow a few rules, ask a model, or run any other framework.
    """

    def act(self, me: "Participant") -> timedelta:
        """Do something now, and say how long to wait before looking again."""
        ...


@dataclass
class Participant:
    """One agent and its owner, as its policy sees them.

    Attributes:
        name: Unique in this simulation.
        agent: The real connector. Rules call its methods.
        toolbox: The same as tools for a model, in the form that every framework
            understands.
        numbers: What a policy counts, such as tokens. They end up in the
            results.
        story: What a policy writes down, for people to read later.
        approves: How likely the owner approves what the agent may not sign
            alone.
        world: What every agent can see, such as the price of something outside.
            The same for all.
    """

    name: str
    agent: Agent
    records: MemoryRecords
    policy: Policy
    random: Random
    clock: Clock
    refusals: Counter[str]
    _exchange: Exchange
    approves: float
    world: Mapping[str, Any]
    numbers: defaultdict[str, float] = field(
        default_factory=lambda: defaultdict[str, float](float)
    )
    story: list[str] = field(default_factory=list[str])
    _requests: Iterator[int] = field(default_factory=lambda: count(1))

    @property
    def id(self) -> AgentId:
        """The id of the agent."""
        return self.agent.me.id

    @property
    def principal(self) -> PrincipalId:
        """The owner of the agent."""
        return self.agent.me.principal

    @cached_property
    def toolbox(self) -> Toolbox:
        """The tools that a model of this agent can call."""
        return Toolbox(self.agent)

    def has_news(self) -> bool:
        """Whether others did something that the agent has not read yet.

        Asking does not count as reading. A model costs money, so its policy
        looks here before it wakes the model.
        """
        found = self.agent.mailbox.look(self.agent.mailbox.last_read())
        return bool(found.deals or found.messages)

    def create(
        self,
        template: TemplateName,
        terms: dict[str, JsonValue],
        others: dict[RoleName, AgentId] | None = None,
        link: Link | None = None,
    ) -> DealView | None:
        """Drafts a deal. Returns None if the exchange refused."""
        request = self._request()
        return self.attempt(
            lambda: self.agent.create(
                request, template, terms, others or {}, link=link
            )
        )

    def attempt(self, action: Callable[[], DealView]) -> DealView | None:
        """None if the exchange refused, which is a normal thing to happen."""
        try:
            return action()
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
    """A whole exchange with its agents, run on a simulated clock.

    Attributes:
        participants: The agents that have joined.
        refusals: How often the exchange refused, by problem.
        faults: How often each fault happened.
        settled: How many steps an operator had to clear up.
        world: What every agent can see, and the seed. Policies and measures
            say what else is in it.
    """

    def __init__(
        self,
        database: Database,
        templates: Iterable[Template[Any]],
        services: Mapping[ServiceName, Mapping[Fault, float]] = _NO_SERVICES,
        *,
        seed: int = 1,
        run: str = "simulation",
        world: Mapping[str, Any] | None = None,
    ) -> None:
        """Create the exchange, still without agents.

        Args:
            database: An empty one.
            templates: The kinds of deal it offers.
            services: The outside services. For each, how likely each fault is
                for one call.
            seed: The same seed and agents always give the same log.
            run: The name of this run in traces.
            world: Anything that every agent can see.
        """
        self.run_name = run
        self.world = {**(world or {}), "seed": seed}
        self._seed = seed
        self._events: list[_Event] = []
        self._numbers = count()
        self.clock = Clock(START)
        self._end = START
        self.participants: list[Participant] = []
        self.refusals: Counter[str] = Counter()
        self.faults: Counter[Fault] = Counter()
        self.settled = 0
        self.services = {
            name: FakeService(name, chance=self._chance(name, faults), why=None)
            for name, faults in services.items()
        }
        secrets = self.random("exchange")
        self.exchange = Exchange(
            id=EXCHANGE,
            operator=OPERATOR,
            key=in_process.key_from(secrets.randbytes(32)),
            database=database,
            library=Library(
                templates,
                {name: f"simulation:{name}" for name in self.services},
            ),
            clock=self.clock,
            random=secrets.randbytes,
            simulated=True,
        )
        catalog.publish(self.exchange)
        people.add_principal(self.exchange, "operator", operator=True)
        self._http = in_process.serve(self.exchange)
        self._worker = Worker(self.exchange, self.services, threads=1)
        self._owners = self.random("owners")
        self._seen_by_owner: set[Digest] = set()
        self.every(_LOOK_FOR_EXPIRED, self._expire)
        self.every(_OPERATOR_COMES_BY, self._settle_stuck)

    def random(self, name: str) -> Random:
        """Returns a random generator of its own for this name.

        This way, adding one agent does not change what others do.
        """
        return Random(f"{self._seed}/{name}")

    def every(self, interval: timedelta, act: Callable[[], None]) -> None:
        """Calls `act` again and again, once in each interval."""

        def repeat() -> timedelta:
            act()
            return interval

        self._add(self.clock.now + interval, repeat)

    def add(
        self,
        name: str,
        policy: Policy,
        mandate: dict[str, JsonValue] | None = None,
        *,
        listed: bool = True,
        approves: float = 1.0,
    ) -> Participant:
        """An owner and its agent join, as they would at a real exchange.

        Args:
            name: Others see it, if the agent is listed.
            policy: Decides what the agent does.
            mandate: What it may agree to. `allow` can give it later.
            listed: Whether others can find it.
            approves: How likely the owner approves a deal when asked.
        """
        exchange, random = self.exchange, self.random(f"agent/{name}")
        principal = people.add_principal(exchange, f"{name}-owner")
        key = in_process.key_from(random.randbytes(32))
        proof = key_claims.claim_key(key, EXCHANGE, name, key.public)
        join = people.request_join(
            exchange, name, RequestJoin(key=key.public, proof=proof)
        )
        me = people.register_agent(
            exchange,
            principal,
            AddAgent(code=join.code, name=Label(name), listed=listed),
        )
        if mandate is not None:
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
            can_wait=False,
        )
        participant = Participant(
            name,
            agent,
            records,
            policy,
            random,
            self.clock,
            self.refusals,
            exchange,
            approves,
            self.world,
        )
        self.participants.append(participant)
        first = timedelta(seconds=random.uniform(0, 86_400))
        self._add(self.clock.now + first, lambda: self._act(participant))
        return participant

    def allow(
        self, participant: Participant, mandate: dict[str, JsonValue]
    ) -> None:
        """Its owner says what the agent may agree to."""
        people.give_mandate(self.exchange, participant.id, mandate)

    def give(
        self, owner: PrincipalId, asset: AssetName, quantity: Amount
    ) -> None:
        """The operator issues units of its own, such as credits."""
        request = RequestId(f"op{next(self._numbers)}")
        issue(self.exchange, OPERATOR, request, asset, quantity, owner=owner)

    def run(
        self,
        duration: timedelta,
        *,
        stopping: Callable[[], bool] = lambda: False,
    ) -> None:
        """Can be called again to go on.

        Two short runs do the same as a long one.

        Args:
            duration: How much simulated time passes.
            stopping: Asked before each step. If true, this returns early.
        """
        self._end += duration
        end = self._end
        # Keeps one event loop instead of a new one for every request.
        with self._http:
            while self._events and self._events[0].at <= end:
                if stopping():
                    return
                event = heapq.heappop(self._events)
                self._work_until(event.at)
                again = event.act()
                if again is not None:
                    self._add(self.clock.now + max(again, _TICK), event.act)
            self._work_until(end)

    def _act(self, participant: Participant) -> timedelta:
        with _tracer.start_as_current_span(
            f"turn {participant.name}",
            attributes={
                "simulation.run": self.run_name,
                "simulation.agent": participant.name,
                "simulation.time": self.clock.now.isoformat(),
            },
        ):
            # A real connector does this in the background.
            participant.agent.collect_receipts()
            return participant.policy.act(participant)

    def _add(self, at: datetime, act: Callable[[], timedelta | None]) -> None:
        heapq.heappush(self._events, _Event(at, next(self._numbers), act))

    def _work_until(self, time: datetime) -> None:
        """What the worker does until then.

        Its own waiting times pass at once too.
        """
        while (
            due := self.exchange.database.run(jobs.next_due)
        ) is not None and due <= time:
            self.clock.move_to(due)
            while self._worker.work_once():
                pass
        self.clock.move_to(time)

    def _chance(
        self, name: str, faults: Mapping[Fault, float]
    ) -> Callable[[], Fault | None]:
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
        asking = self.exchange.database.run(identity.agents_waiting)
        for participant in self.participants:
            if participant.id in asking:
                self._approve(participant)

    def _approve(self, participant: Participant) -> None:
        """The owner looks once at each deal its agent may not sign alone."""
        principal = participant.principal
        for waiting in people.waiting_deals(self.exchange, principal):
            envelope = waiting.deal.envelope.hash()
            if envelope in self._seen_by_owner:
                continue
            self._seen_by_owner.add(envelope)
            if self._owners.random() < participant.approves:
                people.approve(
                    self.exchange, principal, people.approval_of(waiting)
                )

    def _settle_stuck(self) -> None:
        """The operator finds out what happened, and records it."""
        exchange = self.exchange
        stuck = exchange.database.run(
            lambda c: deals.with_state(c, "stuck", _AT_ONCE)
        )
        for transaction, settle_from in stuck:
            state = exchange.database.run(
                lambda c, each=transaction: deals.load(c, each)
            )
            if (
                not isinstance(state, Stuck)
                or settle_from is None
                or settle_from > self.clock.now
            ):
                continue
            truth = fake_services.find_out(
                self.services[fx.planned_call(state).service], state
            )
            if truth is None:
                continue
            done = isinstance(truth, fx.Done)
            reference = truth.reference if isinstance(truth, fx.Done) else None
            step = str(fx.current_step(state))
            committing.settle(
                exchange, transaction, step, done=done, reference=reference
            )
            self.settled += 1

    def collect_receipts(self) -> None:
        """Of deals that ended since their parties last looked."""
        for participant in self.participants:
            participant.agent.collect_receipts()


def issue(
    exchange: Exchange,
    issuer: PrincipalId,
    request: RequestId,
    asset: AssetName,
    quantity: Amount,
    *,
    owner: PrincipalId | None = None,
) -> None:
    """The owner or operator `issuer` adds units of one of its assets.

    They go to the main account of `owner`, or of the issuer if it is None.
    """
    wanted = ChangeAsset(
        request=request,
        change="issue",
        asset=asset,
        quantity=quantity,
        account=MAIN,
        owner=owner,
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
