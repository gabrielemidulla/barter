"""The numbers that alerts are made of.

`deploy/monitoring/alerts.yaml` says when to wake someone.
"""

from datetime import timedelta
import time

from opentelemetry import metrics
from sqlalchemy import Connection, text
import structlog

from transactor.server.exchange import Exchange
from transactor.server.storage import deals, jobs, recovery_mode

_COPY_WITHIN = timedelta(seconds=10)
_ARCHIVE_FAILS = """
    SELECT last_failed_time IS NOT NULL
        AND (last_archived_time IS NULL OR \
last_failed_time > last_archived_time)
    FROM pg_stat_archiver
"""
_log = structlog.stdlib.get_logger()


class Metrics:
    """Measures now and then, and exports the last numbers.

    Costs nothing if nobody listens.
    """

    def __init__(self, exchange: Exchange, *, has_list: bool = False) -> None:
        self._exchange = exchange
        self._copied = self._listed = time.monotonic()
        self._has_list = has_list
        meter = metrics.get_meter("transactor")
        self._deals = meter.create_gauge(
            "transactor.deals",
            description="Deals that have not ended, by state",
        )
        self._jobs = meter.create_gauge(
            "transactor.jobs.waiting", description="Due, not taken"
        )
        self._late = meter.create_gauge(
            "transactor.jobs.lateness",
            unit="s",
            description="How long the oldest job gets nowhere",
        )
        self._open = meter.create_gauge(
            "transactor.open",
            description="0 while the database is being restored",
        )
        self._copy_age = meter.create_gauge(
            "transactor.copy.age",
            unit="s",
            description="Since the second copy had everything",
        )
        self._list_age = meter.create_gauge(
            "transactor.recovery_list.age",
            unit="s",
            description="Since the list was complete",
        )

        self._archive = meter.create_gauge(
            "transactor.archive.failing",
            description="1 if changes do not reach the backup",
        )

    def list_written(self) -> None:
        """Note that the recovery list is complete now."""
        self._listed = time.monotonic()

    def measure(self) -> None:
        """Take all numbers now. Waits up to ten seconds for the second copy."""
        if self._exchange.database.is_copied(_COPY_WITHIN):
            self._copied = time.monotonic()
        else:
            _log.error("the second copy of the database is missing or too slow")
        self._copy_age.set(time.monotonic() - self._copied)
        if self._has_list:
            self._list_age.set(time.monotonic() - self._listed)
        self._exchange.database.run(self._count)

    def _count(self, connection: Connection) -> None:
        for state, count in deals.count_running(connection).items():
            self._deals.set(count, {"state": state})
        waiting, oldest = jobs.count_due(
            connection, now := self._exchange.clock()
        )
        self._jobs.set(waiting)
        self._late.set(
            0 if oldest is None else max(0, (now - oldest).total_seconds())
        )
        failing = connection.execute(text(_ARCHIVE_FAILS)).scalar_one()
        self._archive.set(1 if failing else 0)
        mode = recovery_mode.mode(connection)
        if mode is not recovery_mode.Mode.OPEN:
            _log.error(
                "the exchange takes no changes: the database was restored",
                mode=mode,
            )
        self._open.set(1 if mode is recovery_mode.Mode.OPEN else 0)
