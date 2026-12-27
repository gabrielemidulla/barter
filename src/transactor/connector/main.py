"""Runs the connector for an MCP client that started it."""

from collections.abc import Sequence
import logging
from pathlib import Path
import subprocess
import threading

import httpx2

from transactor.connector import agent as connector_agent
from transactor.connector import watch as watching
from transactor.connector.agent import Agent
from transactor.connector.agent_folder import AgentFolder
from transactor.connector.errors import ConnectorError
from transactor.connector.tools import server

_log = logging.getLogger(__name__)
_COLLECT_EVERY = 30.0
_LIMITS = httpx2.Timeout(30, connect=10)


def http_client() -> httpx2.Client:
    """An HTTP client with the time limits of the connector."""
    return httpx2.Client(
        timeout=_LIMITS, headers={"User-Agent": "transactor-connector"}
    )


def connect(folder: Path) -> None:
    """Speaks MCP on standard input and output, until the client hangs up."""
    with http_client() as http:
        agent = connector_agent.open_agent(AgentFolder(folder), http)
        stop = threading.Event()
        collector = threading.Thread(
            target=_collect, args=(agent, stop), daemon=True
        )
        collector.start()
        try:
            server.build_server(agent).run("stdio")
        finally:
            stop.set()


def watch(folder: Path, command: Sequence[str]) -> None:
    """Runs the command whenever there is news.

    If there is no command, only says so.
    """

    def wake(summary: str) -> bool:
        print(summary, flush=True)
        # No shell, and nothing that another agent wrote.
        return (
            not command or subprocess.run(command, check=False).returncode == 0  # noqa: S603  # The user's own.
        )

    with http_client() as http:
        watching.watch(
            connector_agent.open_agent(AgentFolder(folder), http),
            wake,
            threading.Event(),
        )


def _collect(agent: Agent, stop: threading.Event) -> None:
    while not stop.wait(_COLLECT_EVERY):
        try:
            # First, so that nothing is asked about deals that the exchange has
            # forgotten.
            agent.hand_in()
            agent.collect_receipts()
        except (ConnectorError, OSError) as error:
            _log.warning("Receipts will be fetched later: %s", error)
        except Exception:  # noqa: BLE001  # Or the thread would die unnoticed.
            _log.exception("Receipts will be fetched later")
