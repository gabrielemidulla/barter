"""Many generated requests, right and wrong.

None of them may crash the server.
"""

from collections.abc import Mapping
from contextlib import suppress
import json
from typing import Any
import warnings

from hypothesis import HealthCheck, given, settings
from hypothesis.errors import Unsatisfiable
import pytest
import schemathesis
from schemathesis import GenerationMode
from schemathesis.core import NotSet

from tests.server import helpers
from tests.server.helpers import World
from transactor.protocol import messages
from transactor.protocol.changes import AddStockSystem
from transactor.protocol.keys import Token

UNCHECKED = (
    HealthCheck.too_slow,
    HealthCheck.filter_too_much,
    HealthCheck.data_too_large,
)
SECTIONS = ("Transactions", "Messages", "Catalog", "Agents", "Assets")


@pytest.mark.parametrize(
    "mode", [GenerationMode.POSITIVE, GenerationMode.NEGATIVE]
)
@pytest.mark.parametrize("section", SECTIONS)
def test_no_request_crashes_the_server(
    world: World, section: str, mode: GenerationMode
) -> None:
    atlas, nova = world.buyer(), world.seller()
    deal = world.accepted(atlas, nova)
    message = helpers.ok(atlas.write(nova, files={"a.txt": b"a"})).json()
    known = {
        "transaction": deal["id"],
        "agent": atlas.id,
        "message": messages.message_id(Token(message["token"])),
    }
    login = atlas.login
    if section == "Assets":
        login = "stock-system"
        helpers.ok(nova.owner.confirm(AddStockSystem(code=world.join(login))))
    schema: Any = schemathesis.openapi.from_dict(
        world.http.get("/openapi.json").json()
    )
    tried = 0
    for found in schema.get_all_operations():
        operation = found.ok()
        if section not in operation.definition.raw["tags"]:
            continue
        tried += 1
        with warnings.catch_warnings(), suppress(Unsatisfiable):
            # Some requests have nothing in them that could be wrong.
            warnings.simplefilter("ignore")
            _send_many(world, operation, mode, known, login)
    assert tried


def _send_many(
    world: World,
    operation: Any,
    mode: GenerationMode,
    known: Mapping[str, str],
    login: str,
) -> None:
    path: str = operation.path
    for name, value in known.items():
        path = path.replace(f"{{{name}}}", value)
    method: str = operation.method.upper()

    @settings(max_examples=40, deadline=None, suppress_health_check=UNCHECKED)
    @given(case=operation.as_strategy(generation_mode=mode))
    def send(case: Any) -> None:
        body: Any = b"" if isinstance(case.body, NotSet) else case.body
        content: bytes = (
            body if isinstance(body, bytes) else json.dumps(body).encode()
        )
        headers = {
            "Authorization": f"Bearer {world.token(login)}",
            "Content-Type": "application/json",
        }
        answer = world.http.request(
            method,
            path,
            content=content,
            params=case.query or None,
            headers=headers,
        )
        assert answer.status_code < 500, answer.text

    send()
