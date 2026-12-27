"""The connector's tests trade at a real server.

It is the same one as in the server's own tests.
"""

import pytest

from tests.server.conftest import (
    atlas,
    database,
    nova,
    owner_url,
    postgres,
    world,
)
from transactor.connector import joining

__all__ = [
    "ask_quickly",
    "atlas",
    "database",
    "nova",
    "owner_url",
    "postgres",
    "world",
]


@pytest.fixture(autouse=True)
def ask_quickly(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests' owners answer at once, so there is no need to wait."""
    monkeypatch.setattr(joining, "_ASK_EVERY", 0.02)
