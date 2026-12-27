"""How many log entries can the exchange write each second?

Entries are added one at a time, so this is the limit for the whole exchange.
Run it with `uv run python -m tests.benchmarks.log_rate`. It starts its own
Postgres
and takes under a minute.
"""

from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import timedelta
import statistics
import time

from sqlalchemy import select
from testcontainers.community.postgres import PostgresContainer

from tests.helpers import EXCHANGE, OPERATOR_ID, SENSOR, Listing, ListingTerms
from transactor.protocol import base, key_claims, statements
from transactor.protocol.api import (
    CreateTransaction,
    Label,
    RequestId,
    RequestJoin,
    SignTransaction,
)
from transactor.protocol.changes import AddAgent
from transactor.protocol.ids import TemplateName
from transactor.protocol.keys import PrivateKey
from transactor.protocol.statements import StatementKind
from transactor.server import exchange as server_exchange
from transactor.server.exchange import Exchange
from transactor.server.operations import agreements, catalog, people
from transactor.server.storage import log, migrate, tables
from transactor.server.storage.database import Database
from transactor.server.template_library import Library

SECONDS = 6
THREADS = 4


def make_exchange(url: str, key: str) -> Exchange:
    return Exchange(
        id=EXCHANGE,
        operator=OPERATOR_ID,
        key=PrivateKey.from_json(key),
        database=Database(url, connections=THREADS),
        library=Library([Listing()], {}),
        open_deals_per_agent=10**9,
    )


def trade(exchange: Exchange, name: str, until: float) -> list[float]:
    """One agent that publishes listings as fast as it can.

    Returns the time of each commit.
    """
    principal = people.add_principal(exchange, f"{name}-owner")
    key = PrivateKey.generate()
    proof = key_claims.claim_key(key, EXCHANGE, name, key.public)
    join = people.request_join(
        exchange, name, RequestJoin(key=key.public, proof=proof)
    )
    agent = people.register_agent(
        exchange, principal, AddAgent(code=join.code, name=Label(name))
    ).id
    mandate = people.give_mandate(
        exchange,
        agent,
        {
            "templates": [Listing.name],
            "limits": [],
            "period": "day",
            "expires_at": base.write_time(
                server_exchange.real_time() + timedelta(days=1)
            ),
        },
    ).hash
    times: list[float] = []
    number = 0
    while time.time() < until:
        number += 1
        deal = agreements.create(
            exchange,
            agent,
            CreateTransaction(
                request=RequestId(f"r{number}"),
                template=TemplateName("listing"),
                terms=ListingTerms(item=SENSOR).model_dump(mode="json"),
                others={},
            ),
        )
        for kind in (StatementKind.PROPOSE, StatementKind.COMMIT):
            token = statements.sign(
                key, deal.envelope.hash(), kind, mandate=mandate
            ).token
            started = time.perf_counter()
            agreements.sign(
                exchange, agent, deal.id, SignTransaction(token=token)
            )
            times.append(time.perf_counter() - started)
    return times


def run_process(url: str, key: str, number: int, until: float) -> list[float]:
    exchange = make_exchange(url, key)
    with ThreadPoolExecutor(THREADS) as pool:
        parts = [
            pool.submit(trade, exchange, f"p{number}t{i}u{int(until)}", until)
            for i in range(THREADS)
        ]
        times = [t for part in parts for t in part.result()]
    exchange.database.close()
    return times


def main() -> None:
    key = PrivateKey.generate().to_json()
    with PostgresContainer("postgres:18-alpine", driver="psycopg") as postgres:
        url = postgres.get_connection_url()
        exchange = make_exchange(url, key)
        migrate.migrate(exchange.database)
        catalog.publish(exchange)
        print("processes  requests  entries/s  median ms  slowest 1% ms")
        for processes in (1, 2, 4, 8):
            before = exchange.database.run(
                lambda c: c.execute(
                    select(tables.log_head.c.position)
                ).scalar_one()
            )
            until = time.time() + SECONDS
            with ProcessPoolExecutor(processes) as pool:
                parts = [
                    pool.submit(run_process, url, key, number, until)
                    for number in range(processes)
                ]
                times = [t for part in parts for t in part.result()]
            after = exchange.database.run(
                lambda c: c.execute(
                    select(tables.log_head.c.position)
                ).scalar_one()
            )
            slow = statistics.quantiles(times, n=100)[98]
            print(
                f"{processes:9}  {len(times):8} "
                f" {(after - before) / SECONDS:9.0f} "
                f" {statistics.median(times) * 1000:9.1f}  {slow * 1000:13.1f}"
            )
        exchange.database.run(log.verify)
        exchange.database.close()


if __name__ == "__main__":
    main()
