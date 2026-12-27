"""A second record of every revocation and erasure, kept outside the database.

A restored backup can miss the last minutes. A key that was revoked in them must
not work again, and content that was erased must not come back. So these log
entries are also written as files, to a folder that is not on the database's own
disk. They hold only opaque IDs and hashes.
"""

from collections.abc import Iterator
import os
from pathlib import Path
import tempfile

from sqlalchemy import Connection, select

from transactor.protocol import canonical
from transactor.protocol.base import Struct
from transactor.protocol.canonical import Digest
from transactor.server.storage import log, recovery_mode, tables
from transactor.server.storage.database import Database

KINDS = frozenset(
    {
        "key-revoked",
        "key-replaced",
        "mandate-revoked",
        "mandate-given",
        "inventory-login-removed",
        "template-disabled",
        "receipt-key-replaced",
        "erased",
        "identity-erased",
    }
)
_CHECKED = "checked-up-to.json"
_AT_ONCE = 1000


class Checked(Struct):
    """Every entry up to here that belongs on the list is on it."""

    position: int
    hash: Digest


class RecoveryList:
    """The folder with the second record."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def catch_up(self, database: Database) -> None:
        """Write down everything new.

        Raises OSError if the folder cannot be written.

        In small parts. The folder can be slow, and the database must not wait
        for it.
        """
        while new := database.run(self._read_new):
            for entry in new:
                if (
                    entry.kind in KINDS
                    and not (self._folder / _name(entry)).exists()
                ):
                    self._write(_name(entry), canonical.canonical_json(entry))
            last = new[-1]
            self._write(
                _CHECKED,
                canonical.canonical_json(
                    Checked(position=last.position, hash=last.hash())
                ),
            )

    def _read_new(self, connection: Connection) -> list[log.Entry]:
        if recovery_mode.mode(connection) is recovery_mode.Mode.CHANGED:
            # It would forget how far the old database had come.
            raise recovery_mode.ClosedError
        start = self._start_after(connection)
        return list(log.read(connection, start + _AT_ONCE, after=start))

    def entries(self) -> Iterator[log.Entry]:
        """Oldest first."""
        found = [
            log.Entry.model_validate_json(file.read_bytes())
            for file in self._folder.glob("entry-*.json")
        ]
        yield from sorted(found, key=lambda entry: (entry.at, entry.position))

    def checked(self) -> Checked | None:
        """How far the log had come when it was last compared with this list."""
        try:
            return Checked.model_validate_json(
                (self._folder / _CHECKED).read_bytes()
            )
        except FileNotFoundError:
            return None

    def _start_after(self, connection: Connection) -> int:
        mark = self.checked()
        if mark is None:
            return 0
        same = connection.execute(
            select(tables.log.c.hash).where(
                tables.log.c.position == mark.position
            )
        ).scalar_one_or_none()
        # After a restore, the mark can be about entries that no longer exist.
        return mark.position if same == mark.hash else 0

    def _write(self, name: str, content: bytes) -> None:
        """Whole or not at all, and still there after a power cut."""
        number, temporary = tempfile.mkstemp(dir=self._folder, prefix=".new-")
        try:
            with os.fdopen(number, "wb") as file:
                file.write(content)
                file.flush()
                os.fsync(file.fileno())
            Path(temporary).replace(self._folder / name)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        folder = os.open(self._folder, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


def _name(entry: log.Entry) -> str:
    """Positions repeat after a restore, but hashes do not."""
    return f"entry-{entry.position:012}-{entry.hash()[-12:]}.json"
