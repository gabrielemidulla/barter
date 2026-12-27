from collections.abc import Iterator

import pytest
import structlog

from tests.server.conftest import postgres

__all__ = ["keep_log_settings", "postgres"]


@pytest.fixture(autouse=True)
def keep_log_settings() -> Iterator[None]:
    before = structlog.get_config()
    yield
    structlog.configure(**before)
