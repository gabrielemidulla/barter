"""The folder with everything one agent keeps.

These are its keys, what it knows, and its receipts.
"""

from collections.abc import Iterator
from contextlib import suppress
import json
import os
from pathlib import Path
import stat
import tempfile
from typing import Protocol

from joserfc.errors import JoseError
from joserfc.jwk import ECKey
from pydantic import ValidationError

from transactor.connector.errors import ConnectorError
from transactor.protocol.api import (
    AgentInfo,
    NewsMark,
    ReceiptInfo,
    TransactionInfo,
)
from transactor.protocol.base import Struct
from transactor.protocol.ids import ExchangeId, KeyId, MessageId, TransactionId
from transactor.protocol.keys import PrivateKey, PublicKey
from transactor.protocol.messages import MOST_BYTES, FileName

_OTHERS = 0o077
_KEY = "signing-key.json"
_NEXT_KEY = "next-signing-key.json"
_MY_KEYS = "my-keys.txt"
_NEWS = "news.txt"
# A pipe without a writer would block us. Windows has neither flag.
_NO_LINKS = (
    getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)


class Known(Struct):
    """What the agent learned when it joined.

    The exchange cannot change its first key later.

    Attributes:
        later_keys: The exchange changed its key. Each one was signed by the
            one before it.
        agent: None until the owner has added the agent.
    """

    exchange_url: str
    exchange: ExchangeId
    exchange_key: PublicKey
    later_keys: tuple[PublicKey, ...] = ()
    login_issuer: str
    login_client: str
    agent: AgentInfo | None = None


class Records(Protocol):
    """What an agent remembers about its deals."""

    def remember(self, known: Known) -> None:
        """Saves what the agent knows about its exchange."""
        ...

    def receipts(self) -> Iterator[TransactionId]:
        """The deals whose receipt is saved."""
        ...

    def my_keys(self) -> frozenset[KeyId]:
        """Every signing key this agent ever had."""
        ...

    def keep_deal(self, info: TransactionInfo) -> None:
        """Saves a deal that the agent signs and that has not ended."""
        ...

    def open_deals(self) -> Iterator[TransactionId]:
        """The signed deals that are still waiting for a receipt."""
        ...

    def kept_deal(self, transaction: TransactionId) -> TransactionInfo | None:
        """The saved deal, or None."""
        ...

    def forget_deal(self, transaction: TransactionId) -> None:
        """Removes a saved deal, if there is one."""
        ...

    def keep_receipt(
        self, transaction: TransactionId, receipt: ReceiptInfo
    ) -> None:
        """Saves a receipt. It replaces the saved deal."""
        ...

    def kept_receipt(self, transaction: TransactionId) -> ReceiptInfo | None:
        """The saved receipt, or None."""
        ...

    def receipt_file(self, transaction: TransactionId) -> Path:
        """Where the receipt of this deal is, or would be, saved."""
        ...

    def news_mark(self) -> NewsMark | None:
        """How far this agent has read what others did, or None."""
        ...

    def keep_news_mark(self, mark: NewsMark) -> None:
        """Saves how far this agent has read."""
        ...

    def outgoing_file(self, name: FileName) -> bytes:
        """The content of a file that is to be sent.

        Raises:
            ConnectorError: There is no such file, or it is too large.
        """
        ...

    def keep_incoming(
        self, message: MessageId, name: FileName, data: bytes
    ) -> Path:
        """Saves a file of a message, and returns where it is."""
        ...


class AgentFolder:
    """The files of one agent.

    Files are written whole or not at all, and only the owner of the folder can
    read them.
    """

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        for part in ("", "deals", "receipts", "outbox", "inbox"):
            (folder / part).mkdir(mode=0o700, parents=True, exist_ok=True)
        _check_private(folder, "700")

    def known(self) -> Known | None:
        """What the agent learned when it joined, or None before that."""
        return self._read_saved("agent.json", Known)

    def remember(self, known: Known) -> None:
        """Saves what the agent knows about its exchange."""
        self._write("agent.json", known.model_dump_json(indent=2))

    def signing_key(self) -> PrivateKey:
        """The current signing key.

        Raises:
            ConnectorError: It is missing, damaged, or others can open it.
        """
        text = self._read_secret(_KEY)
        if text is None:
            raise ConnectorError(
                "The signing key is missing. If it is lost, run: transactor"
                " replace-key --lost"
            )
        return _signing_key(text)

    def first_signing_key(self) -> PrivateKey:
        """The signing key, made now if there is none.

        Only for before the agent has joined. Then a missing key only means
        that this is the first try.
        """
        text = self._read_secret(_KEY)
        return (
            self._new_signing_key(_KEY) if text is None else _signing_key(text)
        )

    def next_signing_key(self) -> PrivateKey:
        """The key that will replace the current one.

        It is saved before anyone hears of it.
        """
        text = self._read_secret(_NEXT_KEY)
        return (
            self._new_signing_key(_NEXT_KEY)
            if text is None
            else _signing_key(text)
        )

    def forget_next_signing_key(self) -> None:
        """Deletes the replacement key, if there is one."""
        (self.folder / _NEXT_KEY).unlink(missing_ok=True)

    def use_next_signing_key(self) -> None:
        """Makes the replacement key the current one."""
        (self.folder / _NEXT_KEY).replace(self.folder / _KEY)
        _save_folder(self.folder)

    def my_keys(self) -> frozenset[KeyId]:
        """Every signing key this agent ever had.

        With these it recognises its own signatures.
        """
        listed = frozenset(
            KeyId(line) for line in (self._read(_MY_KEYS) or "").split()
        )
        # Two commands that ran at once can have lost an entry of the list.
        current = self._read_secret(_KEY)
        return (
            listed
            if current is None
            else listed | {_signing_key(current).public.id}
        )

    def _new_signing_key(self, name: str) -> PrivateKey:
        key = PrivateKey.generate()
        self._write(
            _MY_KEYS, "\n".join(sorted({*self.my_keys(), key.public.id}))
        )
        self._write(name, key.to_json(), new=True)
        return key

    def login_key(self) -> ECKey:
        """Only for logging in. It cannot sign a deal."""
        text = self._read_secret("login-key.json")
        if text is None:
            key = ECKey.generate_key("P-256", auto_kid=True)
            self._write(
                "login-key.json",
                json.dumps(key.as_dict(private=True)),
                new=True,
            )
            return key
        try:
            return ECKey.import_key(json.loads(text))
        except (ValueError, JoseError) as error:
            raise ConnectorError("The login key file is damaged.") from error

    def keep_deal(self, info: TransactionInfo) -> None:
        """A deal we signed and that has not ended. Its receipt replaces it."""
        self._write(f"deals/{info.id}.json", info.model_dump_json())

    def open_deals(self) -> Iterator[TransactionId]:
        """The signed deals that are still waiting for a receipt."""
        yield from self._ids("deals")

    def kept_deal(self, transaction: TransactionId) -> TransactionInfo | None:
        """The saved deal, or None."""
        return self._read_saved(f"deals/{transaction}.json", TransactionInfo)

    def forget_deal(self, transaction: TransactionId) -> None:
        """Removes a saved deal, if there is one."""
        (self.folder / "deals" / f"{transaction}.json").unlink(missing_ok=True)

    def kept_receipt(self, transaction: TransactionId) -> ReceiptInfo | None:
        """The saved receipt, or None."""
        return self._read_saved(f"receipts/{transaction}.json", ReceiptInfo)

    def receipts(self) -> Iterator[TransactionId]:
        """The deals whose receipt is saved."""
        yield from self._ids("receipts")

    def receipt_file(self, transaction: TransactionId) -> Path:
        """Where the receipt of this deal is, or would be, saved."""
        return self.folder / "receipts" / f"{transaction}.json"

    def keep_receipt(
        self, transaction: TransactionId, receipt: ReceiptInfo
    ) -> None:
        """Saves a receipt, and removes the saved deal."""
        self._write(f"receipts/{transaction}.json", receipt.model_dump_json())
        self.forget_deal(transaction)

    def news_mark(self) -> NewsMark | None:
        """How far this agent has read what others did."""
        text = self._read(_NEWS)
        try:
            return None if text is None else NewsMark(text)
        except ValueError:
            return (
                None  # Then it hears about everything that is open once more.
            )

    def keep_news_mark(self, mark: NewsMark) -> None:
        """Saves how far this agent has read."""
        self._write(_NEWS, mark)

    def outgoing_file(self, name: FileName) -> bytes:
        """Only from the outbox, and never through a link to somewhere else."""
        path = self.folder / "outbox" / name
        try:
            number = os.open(path, os.O_RDONLY | _NO_LINKS)
            with os.fdopen(number, "rb") as file:
                if not stat.S_ISREG(os.fstat(number).st_mode):
                    raise OSError("not a plain file")
                data = file.read(MOST_BYTES + 1)
        except OSError as error:
            raise ConnectorError(
                f"There is no file {name} in {path.parent}. Files can only be"
                " sent from there."
            ) from error
        if len(data) > MOST_BYTES:
            raise ConnectorError(
                f"{name} is too large. The limit is {MOST_BYTES} bytes."
            )
        return data

    def keep_incoming(
        self, message: MessageId, name: FileName, data: bytes
    ) -> Path:
        """Saves a file of a message in the inbox, and returns its path."""
        folder = self.folder / "inbox" / message
        folder.mkdir(mode=0o700, exist_ok=True)
        self._write(f"inbox/{message}/{name}", data)
        return folder / name

    def _ids(self, part: str) -> Iterator[TransactionId]:
        for file in sorted((self.folder / part).glob("txn_*.json")):
            with suppress(
                ValueError
            ):  # Not one of ours, such as a copy that someone made.
                yield TransactionId(file.stem)

    def _read_saved[T: Struct](self, name: str, kind: type[T]) -> T | None:
        text = self._read(name)
        try:
            return None if text is None else kind.model_validate_json(text)
        except ValidationError as error:
            raise ConnectorError(f"{self.folder / name} is damaged.") from error

    def _read(self, name: str) -> str | None:
        with suppress(FileNotFoundError):
            return (self.folder / name).read_text()
        return None

    def _read_secret(self, name: str) -> str | None:
        with suppress(FileNotFoundError):
            _check_private(self.folder / name, "600")
        return self._read(name)

    def _write(
        self, name: str, content: str | bytes, *, new: bool = False
    ) -> None:
        data = content.encode() if isinstance(content, str) else content
        target = self.folder / name
        # `mkstemp` creates files that only we can read.
        number, temporary = tempfile.mkstemp(dir=target.parent, prefix=".new-")
        try:
            with os.fdopen(number, "wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            if new:
                _publish(Path(temporary), target)
            else:
                Path(temporary).replace(target)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        _save_folder(target.parent)


def _publish(temporary: Path, target: Path) -> None:
    """Gives a new file its name. Never replaces a file.

    This way, two commands at once cannot destroy each other's keys.
    """
    try:
        os.link(temporary, target)
    except FileExistsError as error:
        raise ConnectorError(
            "Another command is using this folder. Run this again."
        ) from error
    temporary.unlink()


def _check_private(path: Path, wanted: str) -> None:
    if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & _OTHERS:
        raise ConnectorError(
            f"Other users of this machine can open {path}. "
            f"If nobody did, run: chmod {wanted} '{path}'"
        )


def _signing_key(text: str) -> PrivateKey:
    try:
        return PrivateKey.from_json(text)
    except (ValueError, JoseError) as error:
        raise ConnectorError("The signing key file is damaged.") from error


def _save_folder(folder: Path) -> None:
    """Make sure a new file's name survives a power cut too."""
    if os.name != "posix":
        return
    number = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(number)
    finally:
        os.close(number)
