"""Notices that this is not the database we knew, so that nobody trades on old data.

Postgres gives a server an ID, and a new timeline whenever a backup is restored or a second copy
takes over. We remember both. If they change, the last moments may be missing, so the exchange
takes no changes until an operator has gone through the recovery.
"""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import ColumnElement, Connection, String, func, literal_column, select, update

from transactor.server.problems import ProblemError
from transactor.server.storage.tables import log_head

CURRENT: ColumnElement[str] = literal_column(
    "(SELECT system_identifier FROM pg_control_system()) || '/' || "
    "left(pg_walfile_name(pg_current_wal_lsn()), 8)",
    String,
)


class Mode(StrEnum):
    OPEN = "open"
    RECOVERING = "recovering"
    """An operator is putting back what was lost. No deal can change yet."""
    CHANGED = "changed"
    """The database was restored or replaced, and nobody has looked at it yet."""


class ClosedError(ProblemError):
    def __init__(self) -> None:
        title = "The exchange is being restored and takes no changes yet. Try again later."
        super().__init__(503, "closed", title)


def mode_of(known: str, current: str, recovering_from: datetime | None) -> Mode:
    if known != current:
        return Mode.CHANGED
    return Mode.OPEN if recovering_from is None else Mode.RECOVERING


def mode(connection: Connection) -> Mode:
    row = connection.execute(
        select(log_head.c.history, log_head.c.recovering_from, CURRENT.label("current"))
    ).one()
    return mode_of(row.history, row.current, row.recovering_from)


def check_open(connection: Connection) -> None:
    if mode(connection) is not Mode.OPEN:
        raise ClosedError


def recovering_from(connection: Connection) -> datetime | None:
    """While recovering: the time of the last thing that the restored database knows."""
    if mode(connection) is not Mode.RECOVERING:
        return None
    return connection.execute(select(log_head.c.recovering_from)).scalar_one()


def start_recovery(connection: Connection, last_known: datetime) -> None:
    """From now on this is the database we know. A second start keeps the earlier time."""
    earlier = func.least(log_head.c.recovering_from, last_known)  # `least` ignores a NULL.
    connection.execute(update(log_head).values(history=CURRENT, recovering_from=earlier))


def end_recovery(connection: Connection) -> None:
    connection.execute(update(log_head).values(recovering_from=None))
