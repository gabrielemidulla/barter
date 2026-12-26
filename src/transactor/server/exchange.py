"""Everything the server's operations share. A simulation builds one with its own clock."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from secrets import token_bytes

from transactor.protocol.canonical import Salt
from transactor.protocol.ids import ExchangeId, PrincipalId
from transactor.protocol.keys import PrivateKey
from transactor.protocol.text import Text
from transactor.server.library import Library
from transactor.server.storage.database import Database
from transactor.server.storage.decisions import Recorder


def real_time() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True, kw_only=True)
class Exchange:
    id: ExchangeId
    operator: PrincipalId
    key: PrivateKey = field(repr=False)
    database: Database
    library: Library
    clock: Callable[[], datetime] = real_time
    random: Callable[[int], bytes] = token_bytes
    simulated: bool = False
    open_deals_per_agent: int = 1000

    def new_id[T: Text](self, kind: type[T], prefix: str) -> T:
        return kind(f"{prefix}_{self.random(16).hex()}")

    def new_salt(self) -> Salt:
        return Salt(self.random(32).hex())

    @property
    def recorder(self) -> Recorder:
        return Recorder(self.key, self.new_salt, self.simulated)
