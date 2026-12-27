"""Takes jobs one by one, and never sends a call that it did not save first."""

import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import timedelta

import structlog
from opentelemetry import metrics, trace
from sqlalchemy.exc import SQLAlchemyError

from transactor.core.effects import Answer, Unknown
from transactor.protocol.ids import ServiceName
from transactor.server.exchange import Exchange
from transactor.server.operations import agreements, effects, erasure, recovery
from transactor.server.storage import history, jobs
from transactor.server.storage.jobs import Job
from transactor.server.storage.recovery_list import RecoveryList
from transactor.server.worker.adapters import Adapter, OutsideCall
from transactor.server.worker.watch import Watch

_MARGIN = timedelta(seconds=30)
"""How much longer than its longest call a worker keeps a job, to save the answer."""
_TRY_SAVING_AGAIN = (0.2, 1.0, 3.0, 5.0)
_LOOK_FOR_JOBS = 1.0
_LOOK_FOR_EXPIRED = 5.0
_WRITE_LIST = 2.0
_ERASE = 600.0
_MEASURE = 15.0
_AFTER_ERROR = 1.0
_log = structlog.stdlib.get_logger()
_tracer = trace.get_tracer("transactor")
_answers = metrics.get_meter("transactor").create_counter(
    "transactor.answers", description="What outside services answered"
)


class Worker:
    """Several threads can share one worker."""

    def __init__(
        self,
        exchange: Exchange,
        adapters: Mapping[ServiceName, Adapter],
        *,
        threads: int = 8,
        recovery_list: RecoveryList | None = None,
    ) -> None:
        self._exchange = exchange
        self._adapters = adapters
        self._threads = threads
        self._recovery_list = recovery_list
        self._watch = Watch(exchange, has_list=recovery_list is not None)
        # One service that hangs must never keep every thread busy.
        self._most_per_service = max(1, threads // 2)
        self._busy: Counter[ServiceName] = Counter()
        self._choosing = threading.Lock()

    def work_once(self) -> bool:
        """Do one step of one deal. False if there is nothing to do."""
        job = self._take()
        if job is None:
            return False
        try:
            with (
                structlog.contextvars.bound_contextvars(transaction=job.transaction),
                _tracer.start_as_current_span(
                    "step", attributes={"transaction": job.transaction, "service": job.service}
                ),
            ):
                if effects.can_do(self._exchange, job, self._adapters):
                    self._work_on(job, self._adapters[job.service])
        finally:
            with self._choosing:
                self._busy[job.service] -= 1
        return True

    def _take(self) -> Job | None:
        with self._choosing:
            full = [name for name, count in self._busy.items() if count >= self._most_per_service]
            now = self._exchange.clock()
            job = self._exchange.database.run(
                lambda connection: (
                    jobs.take(connection, now, now + _MARGIN, but_not=full)
                    if history.mode(connection) is history.Mode.OPEN
                    else None
                )
            )
            if job is not None:
                self._busy[job.service] += 1
            return job

    def _work_on(self, job: Job, adapter: Adapter) -> None:
        # If the second copy is away, stop here, while the step still counts as never sent.
        self._exchange.database.wait_for_copy()
        found = effects.start(self._exchange, job)
        if found is None:
            return
        state, sent_before = found
        call = OutsideCall.for_step(state)
        if sent_before:
            if not self._hold(job, adapter.service.longest_call + _MARGIN):
                return
            if not self._record(job, _ask(adapter.look_up, call, job.service), adapter):
                return
        # If the main database is lost right after the call, the copy still knows about it.
        self._exchange.database.wait_for_copy()
        # The last check before a call that moves money or goods. Waiting may have taken long,
        # and the call must end before anyone else can take the job.
        if self._hold(job, adapter.service.longest_call + _MARGIN):
            self._record(job, _ask(adapter.send, call, job.service), adapter)
        else:
            _log.warning("another worker has taken over, so nothing was sent")

    def _hold(self, job: Job, duration: timedelta) -> bool:
        """Nobody else gets the job for this long. False if someone already has it."""
        until = self._exchange.clock() + duration
        return self._exchange.database.run(lambda connection: jobs.keep(connection, job, until))

    def _record(self, job: Job, answer: Answer, adapter: Adapter) -> bool:
        """Tries for a while, because the answer may be the only proof of what happened."""
        for pause in _TRY_SAVING_AGAIN:
            try:
                return effects.record(self._exchange, job, answer, adapter.service)
            except SQLAlchemyError:
                _log.exception("could not save an answer yet")
                time.sleep(pause)
        return effects.record(self._exchange, job, answer, adapter.service)

    def run(self, stop: threading.Event) -> None:
        """Work until told to stop, then finish the current steps."""
        wake = threading.Event()
        workers = [
            threading.Thread(target=self._keep_working, args=(stop, wake), name=f"worker-{number}")
            for number in range(self._threads)
        ]
        upkeep = [
            threading.Thread(target=_repeat, args=(stop, every, action), name=action.__name__)
            for every, action in (
                (_LOOK_FOR_EXPIRED, self._expire),
                (_WRITE_LIST, self._write_recovery_list),
                (_ERASE, self._erase),
                (_MEASURE, self._watch.measure),
            )
        ]
        for thread in (*workers, *upkeep):
            thread.start()
        while not stop.is_set():
            try:
                jobs.listen(self._exchange.database, wake.set, lambda: not stop.is_set())
            except Exception:
                # Jobs are still found, only up to a second later.
                _log.exception("cannot listen for jobs")
                stop.wait(_AFTER_ERROR)
        wake.set()
        for thread in (*workers, *upkeep):
            thread.join()

    def _keep_working(self, stop: threading.Event, wake: threading.Event) -> None:
        while not stop.is_set():
            try:
                busy = self.work_once()
            except Exception:
                # Nothing is lost: the job is due again when our time with it is over.
                _log.exception("a step failed")
                stop.wait(_AFTER_ERROR)
                continue
            if not busy:
                wake.wait(_LOOK_FOR_JOBS)
                wake.clear()

    def _expire(self) -> None:
        if recovery.is_open(self._exchange):
            agreements.expire_due(self._exchange)

    def _erase(self) -> None:
        if recovery.is_open(self._exchange):
            erasure.erase_due(self._exchange)

    def _write_recovery_list(self) -> None:
        if self._recovery_list is not None:
            with suppress(history.ClosedError):  # `Watch` already says so, less often.
                self._recovery_list.catch_up(self._exchange.database)
                self._watch.list_written()


def _repeat(stop: threading.Event, every: float, action: Callable[[], object]) -> None:
    while not stop.wait(every):
        try:
            action()
        except Exception:
            _log.exception("upkeep failed", action=action.__name__)


def _ask(
    action: Callable[[OutsideCall], Answer], call: OutsideCall, service: ServiceName
) -> Answer:
    try:
        with _tracer.start_as_current_span(f"{service} {action.__name__}"):
            answer = action(call)
    except Exception:
        # A mistake in an adapter tells us nothing about what the service did.
        _log.exception("an adapter failed")
        answer = Unknown()
    _answers.add(1, {"service": service, "answer": type(answer).__name__})
    _log.info(
        "service answered",
        asked=action.__name__,
        operation=call.operation,
        undo=call.undo is not None,
        answer=type(answer).__name__,
    )
    return answer
