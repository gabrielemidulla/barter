"""The parts of an agent that differ in a simulation.

They are its key, its files and its login.

Everything else is the real connector and the real API, so a simulated agent
signs only what a real one would.
"""

import base64
from collections.abc import Iterator
from dataclasses import dataclass
import json
from pathlib import Path
from typing import override

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.testclient import TestClient

from transactor.connector.agent_folder import Known, Records
from transactor.connector.errors import ConnectorError
from transactor.protocol.api import (
    LoginInfo,
    NewsMark,
    ReceiptInfo,
    TransactionInfo,
)
from transactor.protocol.ids import KeyId, MessageId, TransactionId
from transactor.protocol.keys import PrivateKey
from transactor.protocol.messages import FileName
from transactor.server.api import app
from transactor.server.api.dependencies import Services
from transactor.server.api.rate_limit import RateLimit
from transactor.server.exchange import Exchange
from transactor.server.logins import Login, LoginPage, Logins

NOWHERE = "http://simulation"


def key_from(secret: bytes) -> PrivateKey:
    """The same 32 bytes always give the same key.

    Never use this for a real one.
    """
    public = (
        Ed25519PrivateKey.from_private_bytes(secret)
        .public_key()
        .public_bytes_raw()
    )
    jwk = {
        "kty": "OKP",
        "crv": "Ed25519",
        "x": _encode(public),
        "d": _encode(secret),
    }
    return PrivateKey.from_json(json.dumps(jwk))


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class MemoryRecords(Records):
    """The records of one agent, kept in memory instead of its folder.

    Attributes:
        kept: The receipts, by deal.
        outbox: Files that the agent can send, by name.
        inbox: Files that the agent received, by message and name.
    """

    def __init__(self, key: KeyId) -> None:
        self._key = key
        self._deals: dict[TransactionId, TransactionInfo] = {}
        self.kept: dict[TransactionId, ReceiptInfo] = {}
        self.outbox: dict[FileName, bytes] = {}
        self.inbox: dict[tuple[MessageId, FileName], bytes] = {}
        self._mark: NewsMark | None = None

    @override
    def my_keys(self) -> frozenset[KeyId]:
        return frozenset({self._key})

    @override
    def keep_deal(self, info: TransactionInfo) -> None:
        self._deals[info.id] = info

    @override
    def open_deals(self) -> Iterator[TransactionId]:
        yield from list(self._deals)

    @override
    def kept_deal(self, transaction: TransactionId) -> TransactionInfo | None:
        return self._deals.get(transaction)

    @override
    def forget_deal(self, transaction: TransactionId) -> None:
        self._deals.pop(transaction, None)

    @override
    def keep_receipt(
        self, transaction: TransactionId, receipt: ReceiptInfo
    ) -> None:
        self.kept[transaction] = receipt
        self.forget_deal(transaction)

    @override
    def kept_receipt(self, transaction: TransactionId) -> ReceiptInfo | None:
        return self.kept.get(transaction)

    @override
    def receipts(self) -> Iterator[TransactionId]:
        yield from list(self.kept)

    @override
    def remember(self, known: Known) -> None:
        del known  # A simulated exchange never changes its key.

    @override
    def news_mark(self) -> NewsMark | None:
        return self._mark

    @override
    def keep_news_mark(self, mark: NewsMark) -> None:
        self._mark = mark

    @override
    def outgoing_file(self, name: FileName) -> bytes:
        if name not in self.outbox:
            raise ConnectorError(f"There is no file {name} in the outbox.")
        return self.outbox[name]

    @override
    def keep_incoming(
        self, message: MessageId, name: FileName, data: bytes
    ) -> Path:
        self.inbox[message, name] = data
        return Path("in-memory") / message / name

    @override
    def receipt_file(self, transaction: TransactionId) -> Path:
        return Path("in-memory") / f"{transaction}.json"


class _AnyLogin(Logins):
    """Takes the name of a login as its access token.

    This is fine because nobody can attack a simulation.
    """

    def __init__(self) -> None: ...

    @override
    def check(self, token: str) -> Login:
        return Login(token, fresh=False)


@dataclass(frozen=True, slots=True)
class Named:
    """The access token of one agent."""

    login: str

    def token(self, *, not_this: str | None = None) -> str:
        """Returns the login name. It is the same token every time."""
        del not_this
        return self.login


def serve(exchange: Exchange) -> TestClient:
    """The real API, called directly instead of over a network."""
    page = LoginPage(
        address=NOWHERE, token_url=NOWHERE, client="none", public_url=NOWHERE
    )
    services = Services(
        exchange=exchange,
        login=LoginInfo(issuer=NOWHERE, audience="none"),
        logins=_AnyLogin(),
        login_page=page,
        rate_limit=RateLimit(1_000_000),
    )
    return TestClient(app.create_app(services), base_url=NOWHERE)
