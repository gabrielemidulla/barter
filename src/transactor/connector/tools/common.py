"""What all MCP tools share."""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Annotated

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from transactor.connector.errors import ConnectorError
from transactor.protocol.canonical import Digest
from transactor.protocol.ids import TransactionId

READS = ToolAnnotations(read_only_hint=True)
DRAFTS = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True
)
SENDS = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False
)
BINDS = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True
)

type Deal = Annotated[
    TransactionId, Field(description="The ID of the deal, such as txn_...")
]
type Seen = Annotated[
    Digest, Field(description="The hash shown in the preview you have read.")
]


def is_empty(value: object) -> bool:
    """Says whether a field is None, to leave it out."""
    return value is None


@contextmanager
def explained() -> Generator[None]:
    """The model sees what went wrong, and never a traceback."""
    try:
        yield
    except ConnectorError as error:
        raise ToolError(str(error)) from error
