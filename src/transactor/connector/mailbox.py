"""Messages to and from other agents, and what is new.

Files leave only from the outbox folder and arrive only in the inbox folder. A
model that was talked into sending its keys cannot do it with these tools.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
import time

from pydantic import ValidationError

from transactor.connector import checks
from transactor.connector.agent_folder import Known, Records
from transactor.connector.client import Client
from transactor.connector.errors import (
    ConnectorError,
    DishonestError,
    UnreachableError,
)
from transactor.protocol import messages
from transactor.protocol.api import (
    AgentInfo,
    MessageInfo,
    News,
    NewsMark,
    SendMessage,
)
from transactor.protocol.ids import (
    AgentId,
    MessageId,
    PrincipalId,
    TransactionId,
)
from transactor.protocol.keys import InvalidSignatureError
from transactor.protocol.messages import (
    MOST_BYTES,
    Base64,
    FileInfo,
    FileName,
    Message,
    MessageText,
)
from transactor.protocol.statements import Signer

_LOOK_EVERY = 2.0


def real_time() -> datetime:
    """The current time in UTC."""
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Received:
    """A message whose signature has been checked.

    Agents see their own ones in the same way.
    """

    id: MessageId
    content: Message
    sender_principal: PrincipalId


class Mailbox:
    """The messages and news of one agent. Everything received is checked."""

    def __init__(
        self,
        client: Client,
        signer: Signer,
        home: Records,
        known: Known,
        me: AgentInfo,
        *,
        clock: Callable[[], datetime] = real_time,
    ) -> None:
        self._client = client
        self._signer = signer
        self._home = home
        self._known = known
        self._me = me
        self._clock = clock

    def send(
        self,
        to: AgentId,
        text: MessageText,
        *,
        about: TransactionId | None = None,
        files: Sequence[FileName] = (),
    ) -> Received:
        """Signs a message and sends it. `files` are names in the outbox.

        Raises:
            ConnectorError: A file cannot be sent, or the exchange refused.
            UnreachableError: The message may or may not have arrived.
        """
        contents = [self._home.outgoing_file(name) for name in files]
        try:
            message = Message(
                exchange=self._known.exchange,
                sender=self._me.id,
                recipient=to,
                sent_at=self._clock(),
                text=text,
                about=about,
                files=tuple(
                    FileInfo.of(name, data)
                    for name, data in zip(files, contents, strict=True)
                ),
            )
        except ValidationError as error:
            raise ConnectorError(
                f"The files must have different names and at most {MOST_BYTES}"
                " bytes together."
            ) from error
        token = messages.sign_message(self._signer, message)
        wanted = SendMessage(
            token=token, files=tuple(Base64.of(data) for data in contents)
        )
        try:
            answer = self._client.send_message(wanted)
        except UnreachableError as error:
            # The time is part of a message, so a second one would not be
            # recognised as a repeat.
            raise UnreachableError(
                "The exchange cannot be reached. The message may have arrived,"
                " so look at list_messages before you send it again."
            ) from error
        return self.open(answer)

    def read(
        self, other: AgentId | None, before: int | None, limit: int
    ) -> tuple[list[Received], int | None]:
        """The newest ones, oldest first, and where to go on."""
        found = self._client.messages(other, before, limit)
        return [self.open(each) for each in found.items], found.earlier

    def save_files(self, message: MessageId) -> list[Path]:
        """Only when asked for, so that nobody can fill this machine."""
        whole = self._client.message(message)
        found = self.open(whole.info)
        if found.id != message:
            raise DishonestError("The exchange answered with another message.")
        if len(whole.files) != len(found.content.files):
            raise DishonestError(
                "The exchange sent other files than the message names."
            )
        saved: list[Path] = []
        for file, content in zip(found.content.files, whole.files, strict=True):
            if not file.fits(content.data):
                raise DishonestError(
                    "The exchange sent another file than the one that was"
                    " signed."
                )
            saved.append(
                self._home.keep_incoming(message, file.name, content.data)
            )
        return saved

    def news(self, wait_seconds: float) -> News:
        """What others did since the last call.

        This also works if that call was before a restart. If there is
        nothing, waits up to `wait_seconds`.
        """
        deadline = time.monotonic() + wait_seconds
        found = self.look(self.last_read())
        while (
            not (found.deals or found.messages) and time.monotonic() < deadline
        ):
            time.sleep(max(0.0, min(_LOOK_EVERY, deadline - time.monotonic())))
            found = self.look(found.mark)
        return found

    def last_read(self) -> NewsMark | None:
        """How far the news have been read, or None."""
        return self._home.news_mark()

    def has_read(self, news: News) -> None:
        """Notes that these news were read."""
        self._home.keep_news_mark(news.mark)

    def look(self, after: NewsMark | None) -> News:
        """Fetches and checks the news after the mark.

        They are not noted as read.
        """
        news = self._client.news(after)
        for info in news.deals:
            checks.check_deal(info, info.id, self._known.exchange, self._me)
        for info in news.messages:
            self.open(info)
        return news

    def open(self, info: MessageInfo) -> Received:
        """Whether its sender really wrote it, and wrote it to this agent."""
        try:
            content = messages.open_message(info.token, info.key)
        except InvalidSignatureError as error:
            raise DishonestError(
                "The exchange showed a message that is not genuine."
            ) from error
        mine = content.sender == self._me.id
        if content.exchange != self._known.exchange or not (
            mine or content.recipient == self._me.id
        ):
            raise DishonestError(
                "The exchange showed a message that is not for this agent."
            )
        if mine and info.key.id not in self._home.my_keys():
            raise DishonestError(
                "The exchange showed a message of yours that is not yours."
            )
        return Received(
            messages.message_id(info.token), content, info.sender_principal
        )
