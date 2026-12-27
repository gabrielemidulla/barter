"""The parts of an agent that differ in a simulation: its key, its files and its login.

Everything else is the real connector and the real API, so a simulated agent signs only what a
real one would.
"""

import base64
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.testclient import TestClient

from transactor.connector.home import Known
from transactor.connector.problems import ConnectorError
from transactor.protocol.api import LoginInfo, NewsMark, ReceiptInfo, TransactionInfo
from transactor.protocol.ids import KeyId, MessageId, TransactionId
from transactor.protocol.keys import PrivateKey
from transactor.protocol.messages import FileName
from transactor.server.api.app import create_app
from transactor.server.api.callers import Services
from transactor.server.api.limits import RateLimit
from transactor.server.exchange import Exchange
from transactor.server.logins import Login, LoginPage, Logins

NOWHERE = "http://simulation"


def key_from(secret: bytes) -> PrivateKey:
    """The same 32 bytes always give the same key. Never use this for a real one."""
    public = Ed25519PrivateKey.from_private_bytes(secret).public_key().public_bytes_raw()
    jwk = {"kty": "OKP", "crv": "Ed25519", "x": _encode(public), "d": _encode(secret)}
    return PrivateKey.from_json(json.dumps(jwk))


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class MemoryRecords:
    def __init__(self, key: KeyId) -> None:
        self._key = key
        self._deals: dict[TransactionId, TransactionInfo] = {}
        self.kept: dict[TransactionId, ReceiptInfo] = {}
        self.outbox: dict[FileName, bytes] = {}
        self.inbox: dict[tuple[MessageId, FileName], bytes] = {}
        self._mark: NewsMark | None = None

    def my_keys(self) -> frozenset[KeyId]:
        return frozenset({self._key})

    def keep_deal(self, info: TransactionInfo) -> None:
        self._deals[info.id] = info

    def open_deals(self) -> Iterator[TransactionId]:
        yield from list(self._deals)

    def kept_deal(self, transaction: TransactionId) -> TransactionInfo | None:
        return self._deals.get(transaction)

    def forget_deal(self, transaction: TransactionId) -> None:
        self._deals.pop(transaction, None)

    def keep_receipt(self, transaction: TransactionId, receipt: ReceiptInfo) -> None:
        self.kept[transaction] = receipt
        self.forget_deal(transaction)

    def kept_receipt(self, transaction: TransactionId) -> ReceiptInfo | None:
        return self.kept.get(transaction)

    def receipts(self) -> Iterator[TransactionId]:
        yield from list(self.kept)

    def remember(self, known: Known) -> None:
        del known  # A simulated exchange never changes its key.

    def news_mark(self) -> NewsMark | None:
        return self._mark

    def keep_news_mark(self, mark: NewsMark) -> None:
        self._mark = mark

    def outgoing_file(self, name: FileName) -> bytes:
        if name not in self.outbox:
            raise ConnectorError(f"There is no file {name} in the outbox.")
        return self.outbox[name]

    def keep_incoming(self, message: MessageId, name: FileName, data: bytes) -> Path:
        self.inbox[message, name] = data
        return Path("in-memory") / message / name

    def receipt_file(self, transaction: TransactionId) -> Path:
        return Path("in-memory") / f"{transaction}.json"


class _AnyLogin(Logins):
    """Nobody can attack a simulation, so the name of a login is its access token."""

    def __init__(self) -> None: ...

    def check(self, token: str) -> Login:
        return Login(token, fresh=False)


@dataclass(frozen=True, slots=True)
class Named:
    """The access token of one agent."""

    login: str

    def token(self, *, not_this: str | None = None) -> str:
        del not_this
        return self.login


def serve(exchange: Exchange) -> TestClient:
    """The real API, called directly instead of over a network."""
    page = LoginPage(address=NOWHERE, token_url=NOWHERE, client="none", public_url=NOWHERE)
    services = Services(
        exchange=exchange,
        login=LoginInfo(issuer=NOWHERE, audience="none"),
        logins=_AnyLogin(),
        login_page=page,
        rate_limit=RateLimit(1_000_000),
    )
    return TestClient(create_app(services), base_url=NOWHERE)
