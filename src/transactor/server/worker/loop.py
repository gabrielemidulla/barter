"""Takes jobs one by one, and never sends a call that it did not save first."""

import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import timedelta

import structlog
from sqlalchemy.exc import SQLAlchemyError

from transactor.core.effects import Answer, Unknown
from transactor.protocol.ids import ServiceName
from transactor.server.exchange import Exchange
from transactor.server.operations import agreements, effects
from transactor.server.storage import jobs
from transactor.server.storage.jobs import Job
from transactor.server.worker.adapters import Adapter, OutsideCall

_MARGIN = timedelta(seconds=30)
"""How much longer than its longest call a worker keeps a job, to save the answer."""
_TRY_SAVING_AGAIN = (0.2, 1.0, 3.0, 5.0)
_LOOK_FOR_JOBS = 1.0
_LOOK_FOR_EXPIRED = 5.0
_AFTER_ERROR = 1.0
_log = structlog.stdlib.get_logger()


class Worker:
    """Several threads can share one worker."""

    def __init__(
        self, exchange: Exchange, adapters: Mapping[ServiceName, Adapter], *, threads: int = 8
    ) -> None:
        self._exchange = exchange
        self._adapters = adapters
        self._threads = threads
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
            with structlog.contextvars.bound_contextvars(transaction=job.transaction):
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
                lambda connection: jobs.take(connection, now, now + _MARGIN, but_not=full)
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
            if not self._record(job, _ask(adapter.look_up, call), adapter):
                return
        # If the main database is lost right after the call, the copy still knows about it.
        self._exchange.database.wait_for_copy()
        # The last check before a call that moves money or goods. Waiting may have taken long,
        # and the call must end before anyone else can take the job.
        if self._hold(job, adapter.service.longest_call + _MARGIN):
            self._record(job, _ask(adapter.send, call), adapter)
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
        cleaner = threading.Thread(target=self._keep_expiring, args=(stop,), name="expiry")
        for thread in (*workers, cleaner):
            thread.start()
        while not stop.is_set():
            try:
                jobs.listen(self._exchange.database, wake.set, lambda: not stop.is_set())
            except Exception:
                # Jobs are still found, only up to a second later.
                _log.exception("cannot listen for jobs")
                stop.wait(_AFTER_ERROR)
        wake.set()
        for thread in (*workers, cleaner):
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

    def _keep_expiring(self, stop: threading.Event) -> None:
        while not stop.wait(_LOOK_FOR_EXPIRED):
            try:
                agreements.expire_due(self._exchange)
            except Exception:
                _log.exception("could not cancel expired deals")


def _ask(action: Callable[[OutsideCall], Answer], call: OutsideCall) -> Answer:
    try:
        answer = action(call)
    except Exception:
        # A mistake in an adapter tells us nothing about what the service did.
        _log.exception("an adapter failed")
        answer = Unknown()
    _log.info(
        "service answered",
        asked=action.__name__,
        operation=call.operation,
        undo=call.undo is not None,
        answer=type(answer).__name__,
    )
    return answer
