"""Runs the connector for an MCP client that started it."""

import logging
import threading
from pathlib import Path

import httpx

from transactor.connector.agent import Agent, open_agent
from transactor.connector.home import Home
from transactor.connector.problems import ConnectorError
from transactor.connector.tools import build_server

_log = logging.getLogger(__name__)
_COLLECT_EVERY = 30.0
_LIMITS = httpx.Timeout(30, connect=10)


def http_client() -> httpx.Client:
    return httpx.Client(timeout=_LIMITS, headers={"User-Agent": "transactor-connector"})


def connect(folder: Path) -> None:
    """Speaks MCP on standard input and output, until the client hangs up."""
    with http_client() as http:
        agent = open_agent(Home(folder), http)
        stop = threading.Event()
        collector = threading.Thread(target=_collect, args=(agent, stop), daemon=True)
        collector.start()
        try:
            build_server(agent).run("stdio")
        finally:
            stop.set()


def _collect(agent: Agent, stop: threading.Event) -> None:
    while not stop.wait(_COLLECT_EVERY):
        try:
            # First, so that nothing is asked about deals that the exchange has forgotten.
            agent.hand_in()
            agent.collect_receipts()
        except (ConnectorError, OSError) as error:
            _log.warning("Receipts will be fetched later: %s", error)
