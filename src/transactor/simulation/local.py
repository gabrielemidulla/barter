"""The parts of an agent that differ in a simulation: its key, its files and its connection.

Everything else is the real connector, so a simulated agent signs only what a real one would.
"""

import base64
import json
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from transactor.connector.home import Known
from transactor.connector.problems import ConnectorError, ExchangeError
from transactor.protocol.api import (
    AgentInfo,
    BalanceInfo,
    CreateTransaction,
    ExchangeInfo,
    HandIn,
    LoginInfo,
    MandateInfo,
    MessageInfo,
    MessageList,
    News,
    NewsMark,
    ReceiptInfo,
    SendMessage,
    SignTransaction,
    StateName,
    TemplateInfo,
    TransactionInfo,
    TransactionList,
    WholeMessage,
)
from transactor.protocol.ids import AgentId, KeyId, MessageId, TransactionId
from transactor.protocol.keys import PrivateKey
from transactor.protocol.messages import FileName
from transactor.server.exchange import Exchange
from transactor.server.operations import (
    agreements,
    assets,
    catalog,
    messages,
    news,
    people,
    recovery,
)
from transactor.server.problems import ProblemError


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


class LocalConnection:
    """Calls the same operations as the HTTP API, without the network in between."""

    def __init__(self, exchange: Exchange, me: AgentInfo, asked_owner: Callable[[], None]) -> None:
        self._exchange = exchange
        self._me = me
        self._asked_owner = asked_owner

    def mandate(self) -> MandateInfo:
        with _refusals():
            return people.read_mandate(self._exchange, self._me.id)

    def exchange(self) -> ExchangeInfo:
        return ExchangeInfo(
            id=self._exchange.id,
            operator=self._exchange.operator,
            key=self._exchange.key.public,
            login=LoginInfo(issuer="none", audience="none"),
            **recovery.state(self._exchange),
        )

    def hand_in(self, item: HandIn) -> None:
        with _refusals():
            recovery.hand_in(self._exchange, self._me.id, item)

    def templates(self) -> tuple[TemplateInfo, ...]:
        with _refusals():
            return catalog.available(self._exchange)

    def agents(self) -> tuple[AgentInfo, ...]:
        with _refusals():
            return catalog.listed_agents(self._exchange)

    def balances(self) -> tuple[BalanceInfo, ...]:
        with _refusals():
            return assets.read_balances(self._exchange, self._me.principal)

    def create(self, wanted: CreateTransaction) -> TransactionInfo:
        with _refusals():
            return agreements.create(self._exchange, self._me.id, wanted)

    def find(
        self,
        scope: Literal["mine", "public"],
        states: Sequence[StateName],
        after: int,
        limit: int,
        *,
        initiator: AgentId | None = None,
    ) -> TransactionList:
        with _refusals():
            return agreements.find(
                self._exchange,
                self._me.id,
                scope=scope,
                initiator=initiator,
                states=list(states),
                after=after,
                limit=limit,
            )

    def read(self, transaction: TransactionId) -> TransactionInfo:
        with _refusals():
            return agreements.read(self._exchange, self._me.id, transaction)

    def sign(self, transaction: TransactionId, signed: SignTransaction) -> TransactionInfo:
        with _refusals():
            info = agreements.sign(self._exchange, self._me.id, transaction, signed)
        if info.waiting_for_approval:
            self._asked_owner()
        return info

    def discard(self, transaction: TransactionId) -> TransactionInfo:
        with _refusals():
            return agreements.discard(self._exchange, self._me.id, transaction)

    def receipt(self, transaction: TransactionId) -> ReceiptInfo:
        with _refusals():
            return agreements.receipt(self._exchange, self._me.id, transaction)

    def news(self, after: NewsMark | None) -> News:
        with _refusals():
            return news.read(self._exchange, self._me.id, after)

    def send_message(self, wanted: SendMessage) -> MessageInfo:
        with _refusals():
            return messages.send(self._exchange, self._me.id, wanted)

    def messages(self, other: AgentId | None, before: int | None, limit: int) -> MessageList:
        with _refusals():
            return messages.find(
                self._exchange, self._me.id, other=other, before=before, limit=limit
            )

    def message(self, message: MessageId) -> WholeMessage:
        with _refusals():
            return messages.read(self._exchange, self._me.id, message)


@contextmanager
def _refusals() -> Generator[None]:
    try:
        yield
    except ProblemError as error:
        raise ExchangeError(error.problem, error.title) from error
