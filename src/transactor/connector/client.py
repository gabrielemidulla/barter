"""Talks to the exchange over HTTP."""

import time
from collections.abc import Mapping, Sequence
from typing import Any, Literal, Protocol

import httpx2
from pydantic import TypeAdapter, ValidationError

from transactor.connector.problems import DishonestError, ExchangeError, UnreachableError
from transactor.protocol.api import (
    AgentInfo,
    BalanceInfo,
    CreateTransaction,
    ExchangeInfo,
    HandIn,
    JoinInfo,
    KeyInfo,
    MandateInfo,
    MessageInfo,
    MessageList,
    News,
    NewsMark,
    ProblemReport,
    ReceiptInfo,
    ReplaceKey,
    RequestJoin,
    SendMessage,
    SignTransaction,
    StateName,
    TemplateInfo,
    TransactionInfo,
    TransactionList,
    WholeMessage,
)
from transactor.protocol.ids import AgentId, MessageId, TransactionId
from transactor.protocol.struct import Struct

_PAUSES = (0.2, 1.0, 3.0)
_TRY_AGAIN = {429, 502, 503, 504}
_NOT_LOGGED_IN = 401


class Tokens(Protocol):
    def token(self, *, not_this: str | None = None) -> str: ...


class Connection(Protocol):
    """What an agent asks of its exchange. Every refusal is an ExchangeError."""

    def exchange(self) -> ExchangeInfo: ...

    def hand_in(self, item: HandIn) -> None: ...

    def mandate(self) -> MandateInfo: ...

    def templates(self) -> tuple[TemplateInfo, ...]: ...

    def agents(self) -> tuple[AgentInfo, ...]: ...

    def balances(self) -> tuple[BalanceInfo, ...]: ...

    def create(self, wanted: CreateTransaction) -> TransactionInfo: ...

    def find(
        self,
        scope: Literal["mine", "public"],
        states: Sequence[StateName],
        after: int,
        limit: int,
        *,
        initiator: AgentId | None = None,
    ) -> TransactionList: ...

    def read(self, transaction: TransactionId) -> TransactionInfo: ...

    def sign(self, transaction: TransactionId, signed: SignTransaction) -> TransactionInfo: ...

    def discard(self, transaction: TransactionId) -> TransactionInfo: ...

    def receipt(self, transaction: TransactionId) -> ReceiptInfo: ...

    def news(self, after: NewsMark | None) -> News: ...

    def send_message(self, wanted: SendMessage) -> MessageInfo: ...

    def messages(self, other: AgentId | None, before: int | None, limit: int) -> MessageList: ...

    def message(self, message: MessageId) -> WholeMessage: ...


class Client:
    """The connection over HTTP. Repeats a request that may not have arrived.

    That is safe, because the exchange recognises everything it has seen: drafts by their
    request ID, signatures and messages by their content.
    """

    def __init__(self, http: httpx2.Client, url: str, tokens: Tokens | None = None) -> None:
        self._http = http
        self._url = url
        self._tokens = tokens

    def exchange(self) -> ExchangeInfo:
        return self._ask("GET", "/exchange", ExchangeInfo)

    def me(self) -> AgentInfo:
        return self._ask("GET", "/me", AgentInfo)

    def mandate(self) -> MandateInfo:
        return self._ask("GET", "/me/mandate", MandateInfo)

    def join(self, wanted: RequestJoin) -> JoinInfo:
        return self._ask("POST", "/joins", JoinInfo, wanted)

    def replace_key(self, wanted: ReplaceKey) -> KeyInfo:
        return self._ask("PUT", "/me/key", KeyInfo, wanted)

    def templates(self) -> tuple[TemplateInfo, ...]:
        return self._ask("GET", "/templates", tuple[TemplateInfo, ...])

    def agents(self) -> tuple[AgentInfo, ...]:
        return self._ask("GET", "/agents", tuple[AgentInfo, ...])

    def balances(self) -> tuple[BalanceInfo, ...]:
        return self._ask("GET", "/balances", tuple[BalanceInfo, ...])

    def create(self, wanted: CreateTransaction) -> TransactionInfo:
        return self._ask("POST", "/transactions", TransactionInfo, wanted)

    def find(
        self,
        scope: Literal["mine", "public"],
        states: Sequence[StateName],
        after: int,
        limit: int,
        *,
        initiator: AgentId | None = None,
    ) -> TransactionList:
        params = {
            "scope": scope,
            "state": list(states),
            "after": after,
            "limit": limit,
            "initiator": initiator,
        }
        return self._ask("GET", "/transactions", TransactionList, params=params)

    def read(self, transaction: TransactionId) -> TransactionInfo:
        return self._ask("GET", f"/transactions/{transaction}", TransactionInfo)

    def sign(self, transaction: TransactionId, signed: SignTransaction) -> TransactionInfo:
        path = f"/transactions/{transaction}/statements"
        return self._ask("POST", path, TransactionInfo, signed)

    def discard(self, transaction: TransactionId) -> TransactionInfo:
        return self._ask("POST", f"/transactions/{transaction}/discard", TransactionInfo)

    def receipt(self, transaction: TransactionId) -> ReceiptInfo:
        return self._ask("GET", f"/transactions/{transaction}/receipt", ReceiptInfo)

    def news(self, after: NewsMark | None) -> News:
        return self._ask("GET", "/news", News, params={"after": after})

    def send_message(self, wanted: SendMessage) -> MessageInfo:
        return self._ask("POST", "/messages", MessageInfo, wanted)

    def messages(self, other: AgentId | None, before: int | None, limit: int) -> MessageList:
        params = {"other": other, "before": before, "limit": limit}
        return self._ask("GET", "/messages", MessageList, params=params)

    def message(self, message: MessageId) -> WholeMessage:
        return self._ask("GET", f"/messages/{message}", WholeMessage)

    def hand_in(self, item: HandIn) -> None:
        self._ask("POST", "/transactions/handed-in", type(None), item)

    def _ask[T](
        self,
        method: str,
        path: str,
        kind: type[T],
        body: Struct | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> T:
        content = None if body is None else body.model_dump_json().encode()
        params = {name: value for name, value in (params or {}).items() if value is not None}
        answer = self._send(method, path, content, params)
        if answer.is_success:
            try:
                return TypeAdapter(kind).validate_json(answer.content or b"null")
            except ValidationError as error:
                raise DishonestError(
                    "The exchange sent something this connector cannot read. "
                    "One of them may need an update."
                ) from error
        try:
            report = ProblemReport.model_validate_json(answer.content)
        except ValidationError as error:
            raise UnreachableError("The exchange cannot be reached. Try again later.") from error
        raise ExchangeError(report.problem, report.title)

    def _send(
        self, method: str, path: str, content: bytes | None, params: Mapping[str, Any] | None
    ) -> httpx2.Response:
        refused: str | None = None
        for pause in (*_PAUSES, None):
            headers = {"Content-Type": "application/json"} if content is not None else {}
            token = None if self._tokens is None else self._tokens.token(not_this=refused)
            if token is not None:
                headers["Authorization"] = f"Bearer {token}"
            try:
                answer = self._http.request(
                    method, self._url + path, content=content, params=params, headers=headers
                )
            except httpx2.HTTPError as error:
                if pause is None:
                    title = "The exchange cannot be reached. It is safe to try again later."
                    raise UnreachableError(title) from error
            else:
                renew = answer.status_code == _NOT_LOGGED_IN and token and refused is None
                if renew and pause is not None:
                    refused = token
                    continue
                if pause is None or answer.status_code not in _TRY_AGAIN:
                    return answer
            time.sleep(pause)
        raise AssertionError("the last round always returns or raises")
