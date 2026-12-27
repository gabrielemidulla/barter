"""What a simulation leaves behind: a short summary, and files for scoring."""

from collections import Counter
from collections.abc import Generator
from contextlib import contextmanager
import json
import logging
from pathlib import Path
from secrets import token_hex
import sys

from pydantic import JsonValue
from sqlalchemy import Connection, create_engine, make_url, select, text
import structlog
from structlog.typing import EventDict

from transactor.core.states import Cancelled, Draft, Transaction
from transactor.server.storage import deals, log, migrate, tables
from transactor.server.storage.database import Database
from transactor.simulation.runner import Simulation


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


@contextmanager
def fresh_database(server: str, *, keep: bool = False) -> Generator[Database]:
    """A new database on this Postgres server, deleted at the end.

    Touches no other.
    """
    name = f"simulation_{token_hex(4)}"
    _administer(server, f"CREATE DATABASE {name}")
    try:
        # Losing the last moments in a power cut is fine here, and this is much
        # faster.
        _administer(
            server, f"ALTER DATABASE {name} SET synchronous_commit = off"
        )
        url = (
            make_url(server)
            .set(database=name)
            .render_as_string(hide_password=False)
        )
        database = Database(url, connections=2)
        try:
            migrate.migrate(database)
            yield database
        finally:
            database.close()
    finally:
        if not keep:
            _administer(server, f"DROP DATABASE {name} WITH (FORCE)")


def check_server(server: str) -> None:
    """Raises an error from SQLAlchemy if we cannot log in there."""
    _administer(server, "SELECT 1")


def _administer(server: str, command: str) -> None:
    """With a new connection each time.

    A server may close one that waits for hours.
    """
    engine = create_engine(
        make_url(server),
        isolation_level="AUTOCOMMIT",
        connect_args={"connect_timeout": 10},
    )
    try:
        with engine.connect() as connection:
            connection.execute(text(command))
    finally:
        engine.dispose()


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


def save(simulation: Simulation, folder: Path) -> None:
    """`log.jsonl` can be checked, `deals.jsonl` can be read."""
    folder.mkdir(parents=True)
    (folder / "summary.json").write_text(
        json.dumps(summary(simulation), indent=2) + "\n"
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
