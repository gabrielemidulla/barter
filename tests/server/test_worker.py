"""Killing or freezing a worker loses and repeats nothing.

This holds at any point.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
import threading
import time
from typing import Any

import pytest
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.exc import OperationalError

from tests.server import helpers
from tests.server.helpers import ADDRESSES, FULFILMENT, PAYMENTS, Trader, World
from transactor.core.calls import Answer, Service
from transactor.protocol.ids import TransactionId
from transactor.server.errors import ProblemError
from transactor.server.operations import agreements, committing
from transactor.server.storage import jobs
from transactor.server.storage.database import Database
from transactor.server.template_library import Library
from transactor.server.worker.adapters import Adapter, OutsideCall
from transactor.server.worker.loop import Worker
from transactor.simulation.fake_services import FakeService, Fault
from transactor.templates.purchase_order import PurchaseOrder

LEASE = timedelta(seconds=36)
"""Longer than any worker keeps a job without saying so."""
NO_REPEATS = Service(
    can_look_up=True,
    recognises_repeats=False,
    longest_call=timedelta(seconds=5),
)


@dataclass
class Shop:
    """The world, with fake services and a worker."""

    world: World
    atlas: Trader
    nova: Trader
    payments: FakeService = field(
        default_factory=lambda: FakeService("payments")
    )
    fulfilment: FakeService = field(
        default_factory=lambda: FakeService("fulfilment")
    )

    def worker(self, threads: int = 8) -> Worker:
        services = {PAYMENTS: self.payments, FULFILMENT: self.fulfilment}
        return Worker(self.world.exchange, services, threads=threads)

    def commit(self, quantity: str = "1") -> Any:
        deal = self.world.accepted(self.atlas, self.nova, quantity=quantity)
        assert (
            helpers.ok(self.atlas.commit(deal)).json()["state"] == "committing"
        )
        return deal

    def finish(self, worker: Worker | None = None) -> None:
        """Work until nothing is left to do.

        Time passes when there is a wait.
        """
        worker = worker or self.worker()
        for _ in range(400):
            if not worker.work_once():
                if self.world.exchange.database.run(_waiting_jobs) == 0:
                    return
                self.world.clock.advance(timedelta(seconds=36))
        raise AssertionError("the worker never finished")

    def happened(self, deal: Any) -> Counter[str]:
        """What really happened outside for this deal."""
        state = self.nova.get(f"/transactions/{deal['id']}")
        calls = [*self.payments.happened, *self.fulfilment.happened]
        keys = _keys(state)
        return Counter(
            ("undo " if call.undo else "") + call.operation
            for call in calls
            if call.key in keys
        )


def _waiting_jobs(connection: Connection) -> int:
    return connection.execute(
        text("SELECT count(*) FROM jobs WHERE due_at IS NOT NULL")
    ).scalar_one()


def _keys(deal: Any) -> set[str]:
    from transactor.core import calls as fx  # noqa: PLC0415
    from transactor.protocol import canonical  # noqa: PLC0415
    from transactor.protocol.envelope import Envelope  # noqa: PLC0415

    envelope = Envelope.model_validate_json(
        canonical.canonical_json(deal["envelope"])
    )
    return {
        fx.repeat_key(envelope, fx.Step(call, undo))
        for call in range(2)
        for undo in (False, True)
    }


@pytest.fixture
def shop(world: World, atlas: Trader, nova: Trader) -> Shop:
    return Shop(world, atlas, nova)


def test_a_purchase_order_and_its_refund(shop: Shop) -> None:
    atlas, nova = shop.atlas, shop.nova
    deal = shop.commit("50")
    shop.finish()
    assert atlas.state(deal) == "committed"
    assert shop.happened(deal) == {"charge": 1, "ship": 1}
    assert atlas.balance("budget-eur") == ("3650", "0")
    assert atlas.balance("budget-eur", "spent") == ("1350", "0")
    assert nova.balance("sensor", "sold") == ("50", "0")
    helpers.ok(atlas.send("GET", f"/transactions/{deal['id']}/receipt"))

    def refund(quantity: str, amount: str) -> Any:
        terms = {"quantity": quantity, "amount": amount}
        link = {"kind": "reverses", "transaction": deal["id"]}
        back = helpers.ok(
            nova.draft("refund", terms, others={"buyer": atlas.id}, link=link)
        ).json()
        return back, nova.propose(back)

    back, proposed = refund("50", "1350")
    helpers.ok(proposed)
    helpers.ok(atlas.accept(back))
    helpers.ok(nova.commit(back))
    shop.finish()
    assert nova.state(back) == "committed"
    assert shop.payments.happened[-1].request["payment"] == "payments_1"
    assert atlas.balance("budget-eur") == ("5000", "0")
    assert nova.balance("sensor") == ("100", "0")
    _, again = refund("0", "1")
    assert helpers.problem(again) == "linked-deal-does-not-allow-it"


def test_a_failed_shipment_gives_everything_back(shop: Shop) -> None:
    shop.fulfilment.faults.append(Fault.FAIL)
    deal = shop.commit()
    shop.finish()
    assert shop.atlas.state(deal) == "rolled-back"
    assert shop.happened(deal) == {"charge": 1, "undo charge": 1}
    undo = shop.payments.happened[-1].undo
    assert undo is not None
    assert undo.reference == "payments_1"
    assert shop.atlas.balance("budget-eur") == ("5000", "0")
    assert shop.nova.balance("sensor") == ("100", "0")


@pytest.mark.parametrize(
    "fault", [Fault.LOSE_CALL, Fault.LOSE_ANSWER, Fault.TAKE_TIME]
)
def test_a_bad_connection_repeats_nothing(shop: Shop, fault: Fault) -> None:
    shop.payments.faults.append(fault)
    shop.fulfilment.faults.append(fault)
    deal = shop.commit()
    shop.finish()
    assert shop.atlas.state(deal) == "committed"
    assert shop.happened(deal) == {"charge": 1, "ship": 1}


# Stopping a worker at every point


class Killed(BaseException):
    """Not an Exception, so that nothing in the worker can catch it."""


@dataclass
class Trap:
    """Does something the moment a worker passes a certain point."""

    at: int
    action: Callable[[], None]
    passed: int = 0

    def __call__(self) -> None:
        self.passed += 1
        if self.passed == self.at:
            self.action()


class TrappedDatabase(Database):
    """Has a point just before and just after everything that is saved."""

    def __init__(self, real: Database, trap: Trap) -> None:
        self.engine = real.engine
        self.needs_copy = real.needs_copy
        self._trap = trap

    def run[T](self, work: Callable[[Connection], T]) -> T:
        self._trap()
        result = super().run(work)
        self._trap()
        return result


@dataclass
class TrappedAdapter(Adapter):
    real: FakeService
    trap: Trap

    @property
    def service(self) -> Service:
        return self.real.service

    def send(self, call: OutsideCall) -> Answer:
        self.trap()
        answer = self.real.send(call)
        self.trap()
        return answer

    def look_up(self, call: OutsideCall) -> Answer:
        self.trap()
        return self.real.look_up(call)


def _trapped(shop: Shop, trap: Trap) -> Worker:
    database = TrappedDatabase(shop.world.exchange.database, trap)
    services = {
        PAYMENTS: TrappedAdapter(shop.payments, trap),
        FULFILMENT: TrappedAdapter(shop.fulfilment, trap),
    }
    return Worker(replace(shop.world.exchange, database=database), services)


def _die() -> None:
    raise Killed


SCENARIOS: dict[str, tuple[Fault | None, Fault | None, str, dict[str, int]]] = {
    "all goes well": (None, None, "committed", {"charge": 1, "ship": 1}),
    "answers are lost": (
        Fault.LOSE_ANSWER,
        Fault.LOSE_ANSWER,
        "committed",
        {"charge": 1, "ship": 1},
    ),
    "a call is lost": (
        Fault.LOSE_CALL,
        None,
        "committed",
        {"charge": 1, "ship": 1},
    ),
    "shipping fails": (
        None,
        Fault.FAIL,
        "rolled-back",
        {"charge": 1, "undo charge": 1},
    ),
}


@pytest.mark.parametrize("scenario", SCENARIOS)
@pytest.mark.parametrize("how", ["killed", "frozen", "frozen for one step"])
def test_a_worker_stopped_at_any_point(
    shop: Shop, how: str, scenario: str
) -> None:
    charge, ship, expected, outside = SCENARIOS[scenario]
    helpers.ok(shop.nova.owner.issue("sensor", "1000"))
    helpers.ok(shop.atlas.owner.issue("budget-eur", "50000"))
    shop.atlas.owner.give_mandate(
        shop.atlas,
        limits=[{"asset": "EUR", "per_deal": "1500", "per_period": "90000"}],
    )
    shop.nova.owner.give_mandate(
        shop.nova,
        limits=[{"asset": "EUR", "per_deal": "1500", "per_period": "90000"}],
    )

    def let_another_worker_go_on() -> None:
        shop.world.clock.advance(LEASE)
        if how == "frozen":
            shop.finish()
        else:
            # The deal is still committing, but at a later step than the frozen
            # worker thinks.
            shop.worker().work_once()

    point = 0
    while True:
        point += 1
        if charge:
            shop.payments.faults.append(charge)
        if ship:
            shop.fulfilment.faults.append(ship)
        deal = shop.commit()
        trap = Trap(
            point, _die if how == "killed" else let_another_worker_go_on
        )
        worker = _trapped(shop, trap)
        try:
            shop.finish(worker)
        except Killed:
            shop.world.clock.advance(LEASE)
            shop.finish()
        assert shop.atlas.state(deal) == expected, point
        assert shop.happened(deal) == outside, point
        if trap.passed < point:
            break
    assert point > 20
    assert shop.atlas.balance("budget-eur")[1] == "0"
    assert shop.nova.balance("sensor")[1] == "0"


@pytest.mark.parametrize("how", ["killed", "frozen"])
def test_a_service_without_repeat_keys_is_never_called_twice(
    shop: Shop, how: str
) -> None:
    """When we cannot know, the deal waits for a person."""
    shop.payments.abilities = NO_REPEATS

    def let_another_worker_finish() -> None:
        shop.world.clock.advance(LEASE)
        shop.finish()

    seen: Counter[str] = Counter()
    for point in range(1, 25):
        deal = shop.commit()
        worker = _trapped(
            shop,
            Trap(point, _die if how == "killed" else let_another_worker_finish),
        )
        try:
            shop.finish(worker)
        except Killed:
            shop.world.clock.advance(LEASE)
            shop.finish()
        state = shop.atlas.state(deal)
        seen[state] += 1
        assert shop.happened(deal)["charge"] <= 1
        if state == "committed":
            assert shop.happened(deal) == {"charge": 1, "ship": 1}
    assert set(seen) == {"committed", "stuck"}


def test_a_worker_that_wakes_up_too_late_sends_nothing(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An operator may be settling the deal by then."""
    shop.payments.abilities = NO_REPEATS
    deal, frozen = shop.commit(), shop.worker()

    waits: list[Database] = []

    def freeze(database: Database) -> None:
        waits.append(database)
        if len(waits) == 1:
            return
        monkeypatch.undo()
        shop.world.clock.advance(LEASE)
        shop.finish()

    monkeypatch.setattr(Database, "wait_for_copy", freeze)
    assert frozen.work_once()
    assert shop.atlas.state(deal) == "stuck"
    assert shop.payments.happened == []


def test_a_new_job_wakes_the_worker_at_once(shop: Shop) -> None:
    woken, stop = threading.Event(), threading.Event()
    database = shop.world.exchange.database
    thread = threading.Thread(
        target=jobs.listen,
        args=(database, woken.set, lambda: not stop.is_set()),
    )
    thread.start()
    time.sleep(0.3)
    assert not woken.is_set()
    shop.commit()
    assert woken.wait(0.5)
    stop.set()
    thread.join(5)
    assert not thread.is_alive()


def test_many_workers_share_the_work(shop: Shop) -> None:
    deals = [shop.commit() for _ in range(12)]
    stop = threading.Event()
    workers = [shop.worker(threads=3) for _ in range(3)]
    threads = [
        threading.Thread(target=worker.run, args=(stop,)) for worker in workers
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + 20
    while (
        shop.world.exchange.database.run(_waiting_jobs)
        and time.monotonic() < deadline
    ):
        time.sleep(0.05)
        shop.world.clock.advance(timedelta(seconds=0.05))
    late = shop.commit()
    started = time.monotonic()
    while (
        shop.atlas.state(late) != "committed"
        and time.monotonic() < started + 10
    ):
        time.sleep(0.01)
    stop.set()
    for thread in threads:
        thread.join()
    for deal in [*deals, late]:
        assert shop.atlas.state(deal) == "committed"
        assert shop.happened(deal) == {"charge": 1, "ship": 1}


def test_nothing_is_sent_before_the_second_copy_has_it(
    shop: Shop, postgres: str
) -> None:
    """Here the second copy is missing, so the worker has to wait for it."""
    shop.world.exchange.database.needs_copy = True
    deal = shop.commit()
    admin = create_engine(postgres, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:

        def second_copy(name: str) -> None:
            connection.execute(
                text(f"ALTER SYSTEM SET synchronous_standby_names = '{name}'")
            )
            connection.execute(
                text("ALTER SYSTEM SET synchronous_commit = 'local'")
            )
            connection.execute(text("SELECT pg_reload_conf()"))

        second_copy("missing")
        try:
            time.sleep(0.5)
            thread = threading.Thread(target=shop.worker().work_once)
            thread.start()
            thread.join(1.5)
            assert thread.is_alive()
            assert shop.payments.happened == []
            # It still counts as never sent, so a long wait cannot make the deal
            # stuck.
            query = text("SELECT started_at FROM transactions WHERE id = :id")
            started = shop.world.exchange.database.run(
                lambda connection: connection.execute(
                    query, {"id": deal["id"]}
                ).scalar_one()
            )
            assert started is None
            # Everyone else goes on.
            helpers.ok(shop.nova.owner.issue("sensor", "1"))
        finally:
            shop.world.exchange.database.needs_copy = (
                False  # The operator goes on without one.
            )
            connection.execute(
                text("ALTER SYSTEM RESET synchronous_standby_names")
            )
            connection.execute(text("ALTER SYSTEM RESET synchronous_commit"))
            connection.execute(text("SELECT pg_reload_conf()"))
        thread.join(10)
        assert not thread.is_alive()
    admin.dispose()
    assert shop.happened(deal) == {"charge": 1}


# Deals that need an operator


def _stuck(shop: Shop) -> TransactionId:
    """The charge was made, but the service never says so."""
    shop.payments.abilities = replace(
        shop.payments.abilities, can_look_up=False
    )
    shop.payments.faults.append(Fault.LOSE_ANSWER)
    deal = shop.commit()
    shop.finish()
    assert shop.atlas.state(deal) == "stuck"
    assert shop.atlas.balance("budget-eur")[1] == "27"
    return TransactionId(deal["id"])


def _refusal(action: Callable[[], None]) -> str:
    with pytest.raises(ProblemError) as error:
        action()
    return error.value.problem


def test_an_operator_settles_a_step(shop: Shop) -> None:
    deal, exchange = _stuck(shop), shop.world.exchange

    def settle(step: str = "1", *, done: bool = True) -> None:
        committing.settle(
            exchange, deal, step, done=done, reference="pay_7" if done else None
        )

    assert _refusal(settle) == "too-early"
    shop.world.clock.advance(timedelta(seconds=5))
    assert _refusal(lambda: settle("2")) == "wrong-state"

    def nonsense() -> None:
        committing.settle(exchange, deal, "1", done=True, reference="")

    assert _refusal(nonsense) == "invalid"
    settle()
    assert _refusal(settle) == "wrong-state"
    shop.finish()
    assert shop.atlas.state({"id": deal}) == "committed"
    assert shop.happened({"id": deal}) == {"charge": 1, "ship": 1}


def test_an_operator_records_a_failure(shop: Shop) -> None:
    deal = _stuck(shop)
    shop.world.clock.advance(timedelta(seconds=5))
    committing.settle(
        shop.world.exchange, deal, "1", done=False, reference=None
    )
    assert shop.atlas.state({"id": deal}) == "rolled-back"
    assert shop.atlas.balance("budget-eur") == ("5000", "0")


def test_two_operators_settle_one_step_once(shop: Shop) -> None:
    deal = _stuck(shop)
    shop.world.clock.advance(timedelta(seconds=5))
    found: list[str] = []

    def settle(done: bool) -> Any:
        try:
            committing.settle(
                shop.world.exchange, deal, "1", done=done, reference=None
            )
            found.append("settled")
        except ProblemError as error:
            found.append(error.problem)
        return shop.atlas.send("GET", f"/transactions/{deal}")

    helpers.together(lambda: settle(True), lambda: settle(False))
    assert sorted(found) == ["settled", "wrong-state"]


def test_the_worker_asks_again_after_an_outage(shop: Shop) -> None:
    deal = _stuck(shop)
    shop.payments.abilities = replace(shop.payments.abilities, can_look_up=True)
    committing.ask_again(shop.world.exchange, deal)
    assert (
        _refusal(lambda: committing.ask_again(shop.world.exchange, deal))
        == "wrong-state"
    )
    shop.finish()
    assert shop.atlas.state({"id": deal}) == "committed"
    assert shop.happened({"id": deal}) == {"charge": 1, "ship": 1}


def test_a_service_that_is_silent_for_too_long(shop: Shop) -> None:
    shop.payments.faults.extend([Fault.LOSE_CALL] * 1000)
    deal = shop.commit()
    shop.finish()
    assert shop.atlas.state(deal) == "stuck"
    assert shop.happened(deal) == {}


def test_a_worker_leaves_services_it_does_not_know(shop: Shop) -> None:
    deal = shop.commit()
    assert Worker(shop.world.exchange, {}).work_once()
    assert shop.atlas.state(deal) == "committing"
    shop.finish()
    assert shop.atlas.state(deal) == "committed"


def test_expired_deals_are_cancelled(shop: Shop) -> None:
    deal = shop.world.accepted(shop.atlas, shop.nova)
    assert agreements.expire_due(shop.world.exchange) == 0
    shop.world.clock.advance(timedelta(hours=24))
    assert agreements.expire_due(shop.world.exchange) == 1
    assert shop.atlas.get(f"/transactions/{deal['id']}")["reason"] == "expired"


def test_a_service_that_moved_is_not_asked_about_old_calls(shop: Shop) -> None:
    """The new one would not know the old charge, and would repeat it.

    The old one made that charge.
    """
    shop.payments.faults.append(Fault.LOSE_ANSWER)
    deal = shop.commit()
    shop.worker().work_once()
    assert shop.happened(deal) == {"charge": 1}

    exchange, moved = shop.world.exchange, FakeService("moved")
    services = {PAYMENTS: moved, FULFILMENT: shop.fulfilment}
    elsewhere = ADDRESSES | {PAYMENTS: "https://elsewhere.test"}
    for library in (
        Library([PurchaseOrder()], elsewhere),
        Library([], elsewhere),
    ):
        shop.world.clock.advance(timedelta(minutes=2))
        assert Worker(replace(exchange, library=library), services).work_once()
        assert moved.happened == []
    shop.finish()
    assert shop.atlas.state(deal) == "committed"
    assert shop.happened(deal) == {"charge": 1, "ship": 1}


def test_an_answer_survives_a_short_database_problem(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop.payments.abilities = replace(NO_REPEATS, can_look_up=False)
    deal = shop.commit()
    real, failures = committing.record, [1, 2]

    def record(*arguments: Any) -> bool:
        if failures:
            failures.pop()
            raise OperationalError("", {}, Exception("the database is away"))
        return real(*arguments)

    monkeypatch.setattr(committing, "record", record)
    shop.finish()
    assert shop.atlas.state(deal) == "committed"


def test_a_service_that_hangs_does_not_stop_the_others(shop: Shop) -> None:
    """Three deals wait for a payment that hangs.

    Meanwhile another only needs to ship.
    """
    ready = shop.commit()
    worker = shop.worker(threads=2)
    assert worker.work_once()
    assert shop.happened(ready) == {"charge": 1}
    go_on, real = threading.Event(), shop.payments.send

    def hang(call: OutsideCall) -> Answer:
        go_on.wait(20)
        return real(call)

    shop.payments.send = hang
    hanging = [shop.commit() for _ in range(3)]
    # The healthy deal is last in line.
    later = shop.world.clock() + timedelta(seconds=1)
    shop.world.exchange.database.run(
        lambda connection: connection.execute(
            text("UPDATE jobs SET due_at = :later WHERE transaction = :id"),
            {"later": later, "id": ready["id"]},
        )
    )
    shop.world.clock.advance(timedelta(seconds=2))
    stop = threading.Event()
    thread = threading.Thread(target=worker.run, args=(stop,))
    thread.start()
    deadline = time.monotonic() + 10
    while (
        shop.atlas.state(ready) != "committed" and time.monotonic() < deadline
    ):
        time.sleep(0.02)
    assert shop.atlas.state(ready) == "committed"
    assert {shop.atlas.state(deal) for deal in hanging} == {"committing"}
    stop.set()
    go_on.set()
    thread.join(20)
    assert not thread.is_alive()
