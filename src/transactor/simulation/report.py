"""What a simulation leaves behind: a short summary, and files for scoring."""

from collections import Counter
from collections.abc import Iterable, Mapping
import json
import logging
from pathlib import Path
import sys
from typing import Any

from pydantic import JsonValue
from sqlalchemy import Connection, select
import structlog
from structlog.typing import EventDict

from transactor.core.states import Cancelled, Draft, Transaction
from transactor.server.storage import deals, log, tables
from transactor.simulation.engine import Simulation


def write_only_mistakes() -> None:
    """The server's own messages would bury everything else.

    A stuck deal is expected here.
    """

    def drop_stuck(_: object, __: str, event: EventDict) -> EventDict:
        if event.get("event") == "a deal is stuck":
            raise structlog.DropEvent
        return event

    structlog.configure(
        processors=[drop_stuck, structlog.dev.ConsoleRenderer()],
        wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR),
        logger_factory=structlog.PrintLoggerFactory(sys.stderr),
    )


def summary(simulation: Simulation) -> dict[str, JsonValue]:
    """The same seed must give the same summary, down to the last hash."""

    def work(connection: Connection) -> dict[str, JsonValue]:
        head = connection.execute(select(tables.log_head)).one()
        ended: Counter[tuple[str, str]] = Counter()
        for name, state in connection.execute(
            select(
                tables.transactions.c.template_name, tables.transactions.c.state
            )
        ):
            ended[name, state] += 1
        by_template: dict[str, JsonValue] = {}
        for name in sorted({name for name, _ in ended}):
            counts = {
                state: n
                for (kind, state), n in sorted(ended.items())
                if kind == name
            }
            by_template[name] = dict[str, JsonValue](counts)
        return {
            "agents": len(simulation.participants),
            "ended_at": simulation.clock.now.isoformat(),
            "deals": by_template,
            "refused_requests": dict[str, JsonValue](
                sorted(simulation.refusals.items())
            ),
            "faults": {
                str(fault): n for fault, n in sorted(simulation.faults.items())
            },
            "settled_by_operator": simulation.settled,
            "log_entries": head.position,
            "last_hash": head.hash,
        }

    return simulation.exchange.database.run(work)


def save(
    simulation: Simulation,
    folder: Path,
    summary: Mapping[str, Any],
    numbers: Mapping[str, float],
    problems: Iterable[str],
) -> None:
    """Write what happened into a new folder.

    `log.jsonl` can be checked, `deals.jsonl` can be scored, and a story can be
    read.
    """
    folder.mkdir(parents=True)
    result = {
        "summary": summary,
        "numbers": dict(sorted(numbers.items())),
        "problems": list(problems),
    }
    (folder / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    for each in simulation.participants:
        if each.story:
            (folder / f"story-{each.name}.md").write_text(
                "\n\n".join(each.story) + "\n"
            )

    def work(connection: Connection) -> None:
        end = connection.execute(
            select(tables.log_head.c.position)
        ).scalar_one()
        with (folder / "log.jsonl").open("w") as file:
            for entry in log.read(connection, end):
                file.write(entry.model_dump_json() + "\n")
        with (folder / "deals.jsonl").open("w") as file:
            for state in deals.load_all(connection):
                file.write(json.dumps(_describe(state)) + "\n")

    simulation.exchange.database.run(work)


def _describe(state: Transaction) -> JsonValue:
    envelope = state.deal.envelope
    link = envelope.link
    return {
        "transaction": envelope.transaction,
        "state": deals.NAMES[type(state)],
        "reason": str(state.reason) if isinstance(state, Cancelled) else None,
        "template": envelope.template.name,
        "parties": {party.role: party.agent for party in envelope.parties},
        "link": None if link is None else link.model_dump(mode="json"),
        "terms": state.deal.content.terms,
        "signatures": 0 if isinstance(state, Draft) else len(state.signatures),
    }
