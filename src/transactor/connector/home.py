"""The folder with everything one agent keeps: its keys, what it knows, and its receipts."""

import json
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path
from typing import Protocol

from joserfc.errors import JoseError
from joserfc.jwk import ECKey
from pydantic import ValidationError

from transactor.connector.problems import ConnectorError
from transactor.protocol.api import AgentInfo, ReceiptInfo, TransactionInfo
from transactor.protocol.ids import ExchangeId, KeyId, TransactionId
from transactor.protocol.keys import PrivateKey, PublicKey
from transactor.protocol.struct import Struct

_OTHERS = 0o077
_KEY = "signing-key.json"
_NEXT_KEY = "next-signing-key.json"
_MY_KEYS = "my-keys.txt"


class Known(Struct):
    """What the agent learned when it joined. The exchange cannot change its first key later."""

    exchange_url: str
    exchange: ExchangeId
    exchange_key: PublicKey
    later_keys: tuple[PublicKey, ...] = ()
    """The exchange changed its key. Each one was signed by the one before it."""
    login_issuer: str
    login_client: str
    agent: AgentInfo | None = None
    """None until the owner has added the agent."""


class Records(Protocol):
    """What an agent remembers about its deals."""

    def remember(self, known: Known) -> None: ...

    def receipts(self) -> Iterator[TransactionId]: ...

    def my_keys(self) -> frozenset[KeyId]: ...

    def keep_deal(self, info: TransactionInfo) -> None: ...

    def open_deals(self) -> Iterator[TransactionId]: ...

    def kept_deal(self, transaction: TransactionId) -> TransactionInfo | None: ...

    def forget_deal(self, transaction: TransactionId) -> None: ...

    def keep_receipt(self, transaction: TransactionId, receipt: ReceiptInfo) -> None: ...

    def kept_receipt(self, transaction: TransactionId) -> ReceiptInfo | None: ...

    def receipt_file(self, transaction: TransactionId) -> Path: ...


class Home:
    """Files are written whole or not at all, and only the owner of the folder can read them."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        for part in (folder, folder / "deals", folder / "receipts"):
            part.mkdir(mode=0o700, parents=True, exist_ok=True)
        _check_private(folder, "700")

    def known(self) -> Known | None:
        return self._read_saved("agent.json", Known)

    def remember(self, known: Known) -> None:
        self._write("agent.json", known.model_dump_json(indent=2))

    def signing_key(self) -> PrivateKey:
        text = self._read_secret(_KEY)
        if text is None:
            raise ConnectorError(
                "The signing key is missing. If it is lost, run: transactor replace-key --lost"
            )
        return _signing_key(text)

    def first_signing_key(self) -> PrivateKey:
        """Before the agent has joined, a missing key only means that this is the first try."""
        text = self._read_secret(_KEY)
        return self._new_signing_key(_KEY) if text is None else _signing_key(text)

    def next_signing_key(self) -> PrivateKey:
        """The key that will replace the current one. It is saved before anyone hears of it."""
        text = self._read_secret(_NEXT_KEY)
        return self._new_signing_key(_NEXT_KEY) if text is None else _signing_key(text)

    def forget_next_signing_key(self) -> None:
        (self.folder / _NEXT_KEY).unlink(missing_ok=True)

    def use_next_signing_key(self) -> None:
        (self.folder / _NEXT_KEY).replace(self.folder / _KEY)
        _save_folder(self.folder)

    def my_keys(self) -> frozenset[KeyId]:
        """Every signing key this agent ever had, to recognise its own signatures."""
        return frozenset(KeyId(line) for line in (self._read(_MY_KEYS) or "").split())

    def _new_signing_key(self, name: str) -> PrivateKey:
        key = PrivateKey.generate()
        self._write(_MY_KEYS, "\n".join(sorted({*self.my_keys(), key.public.id})))
        self._write(name, key.to_json(), new=True)
        return key

    def login_key(self) -> ECKey:
        """Only for logging in. It cannot sign a deal."""
        text = self._read_secret("login-key.json")
        if text is None:
            key = ECKey.generate_key("P-256", auto_kid=True)
            self._write("login-key.json", json.dumps(key.as_dict(private=True)), new=True)
            return key
        try:
            return ECKey.import_key(json.loads(text))
        except (ValueError, JoseError) as error:
            raise ConnectorError("The login key file is damaged.") from error

    def keep_deal(self, info: TransactionInfo) -> None:
        """A deal we signed and that has not ended. Its receipt replaces it."""
        self._write(f"deals/{info.id}.json", info.model_dump_json())

    def open_deals(self) -> Iterator[TransactionId]:
        for file in sorted((self.folder / "deals").glob("txn_*.json")):
            yield TransactionId(file.stem)

    def kept_deal(self, transaction: TransactionId) -> TransactionInfo | None:
        return self._read_saved(f"deals/{transaction}.json", TransactionInfo)

    def forget_deal(self, transaction: TransactionId) -> None:
        (self.folder / "deals" / f"{transaction}.json").unlink(missing_ok=True)

    def kept_receipt(self, transaction: TransactionId) -> ReceiptInfo | None:
        return self._read_saved(f"receipts/{transaction}.json", ReceiptInfo)

    def receipts(self) -> Iterator[TransactionId]:
        for file in sorted((self.folder / "receipts").glob("txn_*.json")):
            yield TransactionId(file.stem)

    def receipt_file(self, transaction: TransactionId) -> Path:
        return self.folder / "receipts" / f"{transaction}.json"

    def keep_receipt(self, transaction: TransactionId, receipt: ReceiptInfo) -> None:
        self._write(f"receipts/{transaction}.json", receipt.model_dump_json())
        self.forget_deal(transaction)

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

    def _write(self, name: str, text: str, *, new: bool = False) -> None:
        target = self.folder / name
        # `mkstemp` creates files that only we can read.
        number, temporary = tempfile.mkstemp(dir=target.parent, prefix=".new-")
        try:
            with os.fdopen(number, "w") as file:
                file.write(text)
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
    """Never replaces a file, so two commands at once cannot destroy each other's keys."""
    try:
        os.link(temporary, target)
    except FileExistsError as error:
        raise ConnectorError("Another command is using this folder. Run this again.") from error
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
