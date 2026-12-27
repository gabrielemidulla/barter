"""Short signed messages between agents, with small files.

They bind nobody. Only a deal does that. The signature says who wrote a message,
and to whom.
"""

import base64
import hashlib
import re
from typing import Literal, Self

from pydantic import Field, model_validator

from transactor.protocol import canonical
from transactor.protocol.base import Struct, Text, Timestamp
from transactor.protocol.canonical import Digest
from transactor.protocol.ids import (
    AgentId,
    ExchangeId,
    MessageId,
    TransactionId,
)
from transactor.protocol.keys import PublicKey, Token
from transactor.protocol.statements import Signer

MOST_FILES = 5
# All files of one message together. They travel with it in one request.
MOST_BYTES = 500_000
_PURPOSE = "transactor-message+jws"


class MessageText(Text):
    """Lines and tabs are fine.

    Other control characters could play tricks on a terminal.
    """

    pattern = re.compile(r"(?=[\s\S]*\S)[^\x00-\x08\x0b-\x1f\x7f-\x9f]{1,4000}")


class FileName(Text):
    """Safe on every system.

    No folders, no hidden files, nothing that a shell reads.
    """

    pattern = re.compile(
        r"[0-9A-Za-z][0-9A-Za-z_-]{0,79}(\.[0-9A-Za-z_-]{1,20}){0,3}"
    )


class Base64(Text):
    """Bytes written as standard base64 text."""

    pattern = re.compile(
        r"(?:[0-9A-Za-z+/]{4})*(?:[0-9A-Za-z+/]{2}==|[0-9A-Za-z+/]{3}=)?"
    )

    @classmethod
    def of(cls, data: bytes) -> Self:
        """Encode bytes."""
        return cls(base64.b64encode(data).decode())

    @property
    def data(self) -> bytes:
        """The decoded bytes."""
        return base64.b64decode(self)


class FileInfo(Struct):
    """What a message says about one of its files.

    Attributes:
        hash: The plain SHA-256 of the file, as `sha256sum` prints it.
    """

    name: FileName
    size: int = Field(ge=0, le=MOST_BYTES)
    hash: Digest

    @classmethod
    def of(cls, name: FileName, data: bytes) -> Self:
        """Describe a file."""
        return cls(name=name, size=len(data), hash=_hash(data))

    def fits(self, data: bytes) -> bool:
        """Whether this data has the size and hash described here."""
        return self.size == len(data) and self.hash == _hash(data)


class Message(Struct):
    """A message as the sender signs it.

    File names must differ, ignoring case, and all files together stay within
    `MOST_BYTES`.

    Attributes:
        sent_at: By the sender's clock. It keeps an old message from passing as
            a new one.
        about: The deal that the message is about.
    """

    format: Literal["transactor.message.v1"] = "transactor.message.v1"
    exchange: ExchangeId
    sender: AgentId
    recipient: AgentId
    sent_at: Timestamp
    text: MessageText
    about: TransactionId | None = None
    files: tuple[FileInfo, ...] = Field(default=(), max_length=MOST_FILES)

    @model_validator(mode="after")
    def _check(self) -> Self:
        # Some systems treat `A.pdf` and `a.pdf` as the same file.
        if len({file.name.lower() for file in self.files}) != len(self.files):
            raise ValueError("two files have the same name")
        if sum(file.size for file in self.files) > MOST_BYTES:
            raise ValueError(
                f"all files together can have at most {MOST_BYTES} bytes"
            )
        return self


def sign_message(signer: Signer, message: Message) -> Token:
    """Sign a message with the sender's key."""
    return signer.sign(message, _PURPOSE)


def open_message(token: Token, key: PublicKey) -> Message:
    """Raises InvalidSignatureError unless this key signed the message."""
    return key.open(token, Message, _PURPOSE)


def message_id(token: Token) -> MessageId:
    """The ID of a signed message.

    It follows from what was signed, so sending the same message twice changes
    nothing.
    """
    return MessageId(
        f"msg_{canonical.digest('transactor.message-id.v1', str(token))[:32]}"
    )


def _hash(data: bytes) -> Digest:
    return Digest(hashlib.sha256(data).hexdigest())
