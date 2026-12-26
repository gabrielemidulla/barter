"""Checks a saved receipt without asking anyone."""

from pathlib import Path

from pydantic import ValidationError

from transactor.connector.problems import ConnectorError
from transactor.protocol.api import ReceiptInfo
from transactor.protocol.ids import KeyId
from transactor.protocol.keys import InvalidSignatureError
from transactor.protocol.receipts import Receipt, verify


def check_file(file: Path, trusted: KeyId) -> Receipt:
    """The caller has to know the exchange's key, or anyone could have made this file."""
    try:
        info = ReceiptInfo.model_validate_json(file.read_text())
    except (OSError, ValidationError, UnicodeDecodeError) as error:
        raise ConnectorError(f"{file} is not a receipt.") from error
    if info.key.id != trusted:
        raise ConnectorError(f"This receipt was signed by {info.key.id}, and not by {trusted}.")
    try:
        return verify(info.token, info.key, info.content)
    except InvalidSignatureError as error:
        raise ConnectorError(f"This receipt is not genuine: {error}.") from error
