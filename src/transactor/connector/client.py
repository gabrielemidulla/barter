"""Talks to the exchange over HTTP."""

from collections.abc import Mapping, Sequence
import time
from typing import Any, Literal, Protocol

import httpx2
from pydantic import TypeAdapter, ValidationError

from transactor.connector.errors import (
    DishonestError,
    ExchangeError,
    UnreachableError,
)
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
from transactor.protocol.base import Struct
from transactor.protocol.ids import AgentId, MessageId, TransactionId

_PAUSES = (0.2, 1.0, 3.0)
_TRY_AGAIN = {429, 502, 503, 504}
_NOT_LOGGED_IN = 401


class Tokens(Protocol):
    """Where the client gets its access tokens."""

    def token(self, *, not_this: str | None = None) -> str:
        """An access token. `not_this` is one that was just refused."""
        ...


class Client:
    """What an agent asks of its exchange.

    Repeats a request that may not have arrived.

    Every refusal is an ExchangeError. Repeating is safe, because the exchange
    recognises everything it has seen: drafts by their request ID, signatures
    and messages by their content.
    """

    def __init__(
        self, http: httpx2.Client, url: str, tokens: Tokens | None = None
    ) -> None:
        self._http = http
        self._url = url
        self._tokens = tokens

    def exchange(self) -> ExchangeInfo:
        """What the exchange says about itself."""
        return self._ask("GET", "/exchange", ExchangeInfo)

    def me(self) -> AgentInfo:
        """The agent that this login belongs to."""
        return self._ask("GET", "/me", AgentInfo)

    def mandate(self) -> MandateInfo:
        """What the owner lets this agent agree to."""
        return self._ask("GET", "/me/mandate", MandateInfo)

    def join(self, wanted: RequestJoin) -> JoinInfo:
        """Asks to add an agent with this key."""
        return self._ask("POST", "/joins", JoinInfo, wanted)

    def replace_key(self, wanted: ReplaceKey) -> KeyInfo:
        """Changes the signing key of the agent."""
        return self._ask("PUT", "/me/key", KeyInfo, wanted)

    def templates(self) -> tuple[TemplateInfo, ...]:
        """The kinds of deal."""
        return self._ask("GET", "/templates", tuple[TemplateInfo, ...])

    def agents(self) -> tuple[AgentInfo, ...]:
        """The agents on the exchange."""
        return self._ask("GET", "/agents", tuple[AgentInfo, ...])

    def balances(self) -> tuple[BalanceInfo, ...]:
        """What the owner has on the exchange."""
        return self._ask("GET", "/balances", tuple[BalanceInfo, ...])

    def create(self, wanted: CreateTransaction) -> TransactionInfo:
        """Drafts a deal."""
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
        """A page of deals that come after `after`."""
        params = {
            "scope": scope,
            "state": list(states),
            "after": after,
            "limit": limit,
            "initiator": initiator,
        }
        return self._ask("GET", "/transactions", TransactionList, params=params)

    def read(self, transaction: TransactionId) -> TransactionInfo:
        """One deal."""
        return self._ask("GET", f"/transactions/{transaction}", TransactionInfo)

    def sign(
        self, transaction: TransactionId, signed: SignTransaction
    ) -> TransactionInfo:
        """Sends a signed statement about a deal."""
        path = f"/transactions/{transaction}/statements"
        return self._ask("POST", path, TransactionInfo, signed)

    def discard(self, transaction: TransactionId) -> TransactionInfo:
        """Throws a draft away."""
        return self._ask(
            "POST", f"/transactions/{transaction}/discard", TransactionInfo
        )

    def receipt(self, transaction: TransactionId) -> ReceiptInfo:
        """The receipt of a deal that has ended."""
        return self._ask(
            "GET", f"/transactions/{transaction}/receipt", ReceiptInfo
        )

    def news(self, after: NewsMark | None) -> News:
        """What others did after the mark. None asks from the start."""
        return self._ask("GET", "/news", News, params={"after": after})

    def send_message(self, wanted: SendMessage) -> MessageInfo:
        """Sends a signed message."""
        return self._ask("POST", "/messages", MessageInfo, wanted)

    def messages(
        self, other: AgentId | None, before: int | None, limit: int
    ) -> MessageList:
        """A page of messages, with one agent or with all."""
        params = {"other": other, "before": before, "limit": limit}
        return self._ask("GET", "/messages", MessageList, params=params)

    def message(self, message: MessageId) -> WholeMessage:
        """One message with the content of its files."""
        return self._ask("GET", f"/messages/{message}", WholeMessage)

    def hand_in(self, item: HandIn) -> None:
        """Gives the exchange what it may have lost in a restore."""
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
        params = {
            name: value
            for name, value in (params or {}).items()
            if value is not None
        }
        answer = self._send(method, path, content, params)
        if answer.is_success:
            try:
                return TypeAdapter(kind).validate_json(
                    answer.content or b"null"
                )
            except ValidationError as error:
                raise DishonestError(
                    "The exchange sent something this connector cannot read. "
                    "One of them may need an update."
                ) from error
        try:
            report = ProblemReport.model_validate_json(answer.content)
        except ValidationError as error:
            raise UnreachableError(
                "The exchange cannot be reached. Try again later."
            ) from error
        raise ExchangeError(report.problem, report.title)

    def _send(
        self,
        method: str,
        path: str,
        content: bytes | None,
        params: Mapping[str, Any] | None,
    ) -> httpx2.Response:
        refused: str | None = None
        for pause in (*_PAUSES, None):
            headers = (
                {"Content-Type": "application/json"}
                if content is not None
                else {}
            )
            token = (
                None
                if self._tokens is None
                else self._tokens.token(not_this=refused)
            )
            if token is not None:
                headers["Authorization"] = f"Bearer {token}"
            try:
                answer = self._http.request(
                    method,
                    self._url + path,
                    content=content,
                    params=params,
                    headers=headers,
                )
            except httpx2.HTTPError as error:
                if pause is None:
                    title = (
                        "The exchange cannot be reached. It is safe to try"
                        " again later."
                    )
                    raise UnreachableError(title) from error
            else:
                renew = (
                    answer.status_code == _NOT_LOGGED_IN
                    and token
                    and refused is None
                )
                if renew and pause is not None:
                    refused = token
                    continue
                if pause is None or answer.status_code not in _TRY_AGAIN:
                    return answer
            time.sleep(pause)
        raise AssertionError("the last round always returns or raises")
