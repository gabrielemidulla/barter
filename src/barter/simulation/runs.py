"""Runs a scenario, once for every seed and every value to vary."""

from collections.abc import Callable, Collection, Generator, Iterable, Mapping
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
import functools
import multiprocessing
from pathlib import Path
from secrets import token_hex
import signal
import threading
from typing import Any

from opentelemetry import trace
from sqlalchemy import create_engine, make_url, text

from barter.server import observability
from barter.server.storage import migrate
from barter.server.storage.database import Database
from barter.simulation import audit, measures, report, scenario
from barter.simulation.engine import Simulation
from barter.simulation.scenario import Scenario

_tracer = trace.get_tracer("barter.simulation")


@dataclass(frozen=True, slots=True)
class Run:
    """One simulation that is still to run.

    Attributes:
        name: Unique. Traces and output folders use it.
        varied: The values that make it differ from the others.
    """

    name: str
    scenario: Scenario
    seed: int
    varied: Mapping[str, Any] = field(default_factory=dict[str, Any])


@dataclass(frozen=True, slots=True)
class Result:
    """What came out of one run.

    Attributes:
        summary: Deals, refusals and faults. The same seed gives the same
            summary, down to the last hash of the log.
        numbers: Every measure, by name.
        problems: What the audit found, and every expectation that was not met.
    """

    run: Run
    summary: Mapping[str, Any]
    numbers: Mapping[str, float]
    problems: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Options:
    """Where and how to run.

    Attributes:
        server: A Postgres server where this account may create databases.
        output: A folder that gets one folder for each run.
        telemetry_url: An OpenTelemetry collector that gets the traces.
        keep: Do not delete the databases.
    """

    server: str
    output: Path | None = None
    telemetry_url: str | None = None
    keep: bool = False


def plan(
    name: str,
    content: dict[str, Any],
    seeds: Iterable[int],
    cases: Collection[str] = (),
) -> list[Run]:
    """One run for each seed, case and combination under `vary`.

    Args:
        name: The start of the name of each run.
        content: What `scenario.read` returns.
        seeds: Each one gives another course of events.
        cases: Run only these. Nothing means all of them.

    Raises:
        ValueError: The content does not describe a simulation.
    """
    batch = token_hex(3)
    pairs = [
        (varied, each, seed)
        for varied, each in scenario.variants(content)
        for seed in seeds
        if not cases or varied.get("case") in cases
    ]
    if not pairs:
        raise ValueError("there is nothing to run, so check the case")
    return [
        Run(f"{name}-{batch}-{number}", each, seed, varied)
        for number, (varied, each, seed) in enumerate(pairs, 1)
    ]


def run_all(
    runs: list[Run], options: Options, at_once: int
) -> Generator[Result]:
    """Every result, in the order of the runs.

    Each run has a process of its own.
    """
    if len(runs) == 1:
        yield run_one(runs[0], options)
        return
    with ProcessPoolExecutor(
        at_once, mp_context=multiprocessing.get_context("spawn")
    ) as pool:
        try:
            yield from pool.map(run_one, runs, [options] * len(runs))
        except BaseException:
            for process in multiprocessing.active_children():
                process.terminate()
            raise
        finally:
            pool.shutdown(cancel_futures=True)


def run_one(run: Run, options: Options) -> Result:
    """Run one simulation in a database of its own, and check it.

    Raises:
        ValueError: The scenario names something that does not exist.
    """
    report.write_only_mistakes()
    flush = _send_telemetry(options.telemetry_url)
    try:
        with (
            _stopping_between_steps() as stopping,
            fresh_database(options.server, keep=options.keep) as database,
        ):
            simulation = scenario.open_simulation(
                run.scenario, database, seed=run.seed, run=run.name
            )
            simulation.run(
                timedelta(days=run.scenario.days), stopping=stopping.is_set
            )
            if stopping.is_set():
                raise SystemExit(130)
            result = judge(run, simulation)
            if options.output is not None:
                report.save(
                    simulation,
                    options.output / run.name,
                    result.summary,
                    result.numbers,
                    result.problems,
                )
        _trace(result)
        return result
    finally:
        flush()


@contextmanager
def _stopping_between_steps() -> Generator[threading.Event]:
    """Set by Ctrl-C or a request to end.

    An error in the middle of a step could leave the database behind, or wait
    forever for a thread. The same signal a second time does stop at once.
    """
    stopping = threading.Event()
    if threading.current_thread() is not threading.main_thread():
        yield stopping  # Python tells only the main thread about signals.
        return
    seen: set[int] = set()

    def stop(number: int, _: object) -> None:
        if number in seen:
            raise SystemExit(128 + number)
        seen.add(number)
        stopping.set()

    signals = (signal.SIGINT, signal.SIGTERM)
    before = [signal.signal(each, stop) for each in signals]
    try:
        yield stopping
    finally:
        for each, handler in zip(signals, before, strict=True):
            signal.signal(each, handler)


# A process can run several simulations, but can only start this once.
@functools.cache
def _send_telemetry(url: str | None) -> Callable[[], None]:
    # Agents do in seconds what takes days, so far more spans have to wait.
    return observability.send_telemetry("simulation", url, most_waiting=200_000)


def judge(run: Run, simulation: Simulation) -> Result:
    """Measures and checks a simulation that has ended."""
    numbers: dict[str, float] = {}
    for measure in (
        *measures.ALWAYS,
        *(scenario.load(name) for name in run.scenario.measures),
    ):
        numbers |= measure(simulation)
    problems = audit.find_problems(simulation)
    known = {name.partition(".")[0] for name in numbers} | {
        participant.name for participant in simulation.participants
    }
    for name, wanted in run.scenario.expect.items():
        low, high = wanted if isinstance(wanted, tuple) else (wanted, wanted)
        if name.partition(".")[0] not in known:
            problems.append(f"nothing measures {name}")
            continue
        found = numbers.get(name, 0)
        if not low <= found <= high:
            problems.append(f"{name} is {found:g} and not {_range(low, high)}")
    return Result(run, report.summary(simulation), numbers, tuple(problems))


def _range(low: float, high: float) -> str:
    return f"{low:g}" if low == high else f"from {low:g} to {high:g}"


def _trace(result: Result) -> None:
    """One span for the whole run, so that Grafana can list all of them."""
    with _tracer.start_as_current_span("simulation") as span:
        span.set_attribute("simulation.run", result.run.name)
        span.set_attribute("simulation.seed", result.run.seed)
        span.set_attribute("simulation.problems", len(result.problems))
        for name, value in result.run.varied.items():
            span.set_attribute(f"vary.{name}", str(value))
        for name, number in result.numbers.items():
            if name.startswith(("deals.", "total.")):
                span.set_attribute(name, number)


@contextmanager
def fresh_database(server: str, *, keep: bool = False) -> Generator[Database]:
    """A new database on this Postgres server, deleted at the end.

    Touches no other.
    """
    name = f"simulation_{token_hex(4)}"
    administer(server, f"CREATE DATABASE {name}")
    try:
        # Losing the last moments in a power cut is fine here, and this is much
        # faster.
        administer(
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
            administer(server, f"DROP DATABASE {name} WITH (FORCE)")


def administer(server: str, command: str) -> None:
    """Runs one command on the server, with a new connection each time.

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
