"""Everything the server's operations share.

A simulation builds one with its own clock.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from secrets import token_bytes

from transactor.protocol.base import Text
from transactor.protocol.canonical import Salt
from transactor.protocol.ids import ExchangeId, PrincipalId
from transactor.protocol.keys import PrivateKey
from transactor.server.errors import ProblemError
from transactor.server.storage.database import Database
from transactor.server.storage.decisions import Recorder
from transactor.server.template_library import Library

_CONFIRM_WITHIN = timedelta(seconds=10)


class NotConfirmedError(ProblemError):
    """A change is saved, but the second copy lacks it."""

    def __init__(self) -> None:
        title = (
            "This is done and already counts, but the second copy of the"
            " database does not have it yet. Do it again in a few minutes to be"
            " sure."
        )
        super().__init__(503, "not-confirmed", title)


def real_time() -> datetime:
    """The current time in UTC."""
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True, kw_only=True)
class Exchange:
    """One exchange: its identity, database, templates and limits.

    Attributes:
        key: Signs receipts and confirmation pages.
        clock: The current time. A simulation puts its own here.
        random: Returns this many random bytes.
        erase_after: How long deals with personal data stay after their last
            possible refund. None keeps them.
        messages_per_day: How many one agent can send.
    """

    id: ExchangeId
    operator: PrincipalId
    key: PrivateKey = field(repr=False)
    database: Database
    library: Library
    clock: Callable[[], datetime] = real_time
    random: Callable[[int], bytes] = token_bytes
    simulated: bool = False
    open_deals_per_agent: int = 1000
    erase_after: timedelta | None = timedelta(days=30)
    keep_messages: timedelta = timedelta(days=30)
    messages_per_day: int = 500
    message_bytes_per_day: int = 10_000_000

    def new_id[T: Text](self, kind: type[T], prefix: str) -> T:
        """A new random ID of this kind, such as `txn_1f0c...`."""
        return kind(f"{prefix}_{self.random(16).hex()}")

    def new_salt(self) -> Salt:
        """A new random salt for a hash."""
        return Salt(self.random(32).hex())

    def confirm(self) -> None:
        """Wait until the second copy of the database has everything.

        Call this before telling someone that a revocation or erasure is safe
        from any single failure.

        Raises:
            NotConfirmedError: The copy did not have it in time. The change is
                saved all the same.
        """
        if not self.database.is_copied(within=_CONFIRM_WITHIN):
            raise NotConfirmedError

    @property
    def recorder(self) -> Recorder:
        """Saves decisions, signing receipts with our key."""
        return Recorder(self.key, self.new_salt, self.simulated)
