from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
import pytest

from transactor.protocol import messages, statements
from transactor.protocol.ids import AgentId, ExchangeId
from transactor.protocol.keys import InvalidSignatureError, PrivateKey
from transactor.protocol.messages import (
    MOST_BYTES,
    Base64,
    FileInfo,
    FileName,
    Message,
    MessageText,
)
from transactor.protocol.statements import StatementKind

MANDATE = "0" * 64


def _message(**changes: Any) -> Message:
    values: dict[str, Any] = {
        "exchange": ExchangeId("exc_test"),
        "sender": AgentId("agt_atlas"),
        "recipient": AgentId("agt_nova"),
        "sent_at": datetime(2026, 12, 26, tzinfo=UTC),
        "text": MessageText("What do you call your sensors?"),
    }
    return Message(**(values | changes))


def test_a_message_is_what_its_sender_signed() -> None:
    key = PrivateKey.generate()
    token = messages.sign_message(key, _message())
    assert messages.open_message(token, key.public) == _message()
    assert messages.message_id(token) == messages.message_id(
        messages.sign_message(key, _message())
    )
    assert messages.message_id(token) != messages.message_id(
        messages.sign_message(key, _message(text=MessageText("No.")))
    )
    with pytest.raises(InvalidSignatureError):
        messages.open_message(token, PrivateKey.generate().public)


def test_a_message_never_passes_as_a_statement_about_a_deal() -> None:
    key = PrivateKey.generate()
    with pytest.raises(InvalidSignatureError):
        statements.check(messages.sign_message(key, _message()), key.public)
    statement = statements.sign(
        key,
        message_hash := FileInfo.of(FileName("a"), b"").hash,
        StatementKind.WITHDRAW,
    )
    assert statement.statement.envelope == message_hash
    with pytest.raises(InvalidSignatureError):
        messages.open_message(statement.token, key.public)


@pytest.mark.parametrize("name", ["offer.pdf", "a", "Plan_2-final.tar.gz"])
def test_plain_file_names(name: str) -> None:
    assert FileName(name) == name


@pytest.mark.parametrize(
    "name",
    [
        "",
        ".",
        "..",
        "../x",
        "a/b",
        "a\\b",
        ".bashrc",
        "-rf",
        "a b",
        "a.",
        "a\n",
        "a\x00",
        "x" * 200,
    ],
)
def test_file_names_that_could_do_harm(name: str) -> None:
    with pytest.raises(ValueError, match="not a valid FileName"):
        FileName(name)


@pytest.mark.parametrize("text", ["", " \n\t", "a\x1b[2J", "a\rb", "x" * 4001])
def test_texts_that_are_refused(text: str) -> None:
    with pytest.raises(ValueError, match="not a valid MessageText"):
        MessageText(text)


@pytest.mark.parametrize("data", [b"", b"a", b"ab", b"abc", bytes(range(256))])
def test_files_travel_as_base64(data: bytes) -> None:
    assert Base64.of(data).data == data


@pytest.mark.parametrize(
    "text", ["a", "ab", "abc", "ab=c", "ab-_", "abcd=", "ab==ab=="]
)
def test_broken_base64(text: str) -> None:
    with pytest.raises(ValueError, match="not a valid Base64"):
        Base64(text)


def test_files_have_different_names_and_are_small() -> None:
    one, same = (
        FileInfo.of(FileName("a.txt"), b"1"),
        FileInfo.of(FileName("A.txt"), b"2"),
    )
    with pytest.raises(ValidationError, match="the same name"):
        _message(files=(one, same))
    half = b"x" * (MOST_BYTES // 2 + 1)
    with pytest.raises(ValidationError, match="all files together"):
        _message(
            files=tuple(FileInfo.of(FileName(name), half) for name in "ab")
        )
