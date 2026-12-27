"""Commands for trying things out before they are real."""

from datetime import timedelta
import json
from pathlib import Path
from typing import Annotated

import typer

from transactor.cli import errors

app = typer.Typer()


@app.command(rich_help_panel="Simulation")
def simulate(
    *,
    server: Annotated[
        str,
        typer.Option(
            envvar="TRANSACTOR_SIMULATION_SERVER",
            help="A Postgres server where this account may create a database.",
        ),
    ],
    agents: Annotated[int, typer.Option(min=2, max=1000)] = 100,
    days: Annotated[int, typer.Option(min=1, max=3650)] = 90,
    seed: int = 1,
    output: Annotated[
        Path | None,
        typer.Option(
            help="A new folder for the log and the deals, for scoring."
        ),
    ] = None,
    keep: Annotated[
        bool, typer.Option("--keep", help="Do not delete the database.")
    ] = False,
) -> None:
    """Let scripted agents trade for a while.

    Then check that everything adds up.

    It creates a database of its own and deletes it afterwards.
    """
    from signal import SIGTERM, signal
    import sys

    with errors.needs("simulation"):
        from sqlalchemy.exc import ArgumentError, OperationalError

        from transactor.simulation import (
            audit,
            market,
            report,
        )
        from transactor.simulation.runner import Simulation

    if output is not None and output.exists():
        raise typer.BadParameter(
            f"{output} exists already.", param_hint="--output"
        )
    report.write_only_mistakes()

    def stop(*_: object) -> None:
        """End as Ctrl-C does, so that the database is deleted."""
        sys.exit(143)

    signal(SIGTERM, stop)
    try:
        report.check_server(server)
    except (ArgumentError, OperationalError) as error:
        reason = str(error).splitlines()[0]
        typer.echo(
            f"Not possible: cannot use this Postgres server. {reason}", err=True
        )
        raise typer.Exit(1) from error
    with report.fresh_database(server, keep=keep) as database:
        simulation = Simulation(
            database,
            market.TEMPLATES,
            market.SERVICES,
            seed=seed,
            faults=market.FAULTS,
        )
        market.open_market(simulation, agents)
        with typer.progressbar(range(days), label="Simulated days") as each_day:
            for _ in each_day:
                simulation.run(timedelta(days=1))
        problems = audit.find_problems(simulation)
        typer.echo(json.dumps(report.summary(simulation), indent=2))
        if output is not None:
            report.save(simulation, output)
        if keep:
            typer.echo(f"The database is {database.engine.url.database}.")
        for problem in problems:
            typer.echo(f"Problem: {problem}", err=True)
    if problems:
        raise typer.Exit(1)
    typer.echo("Everything adds up.")


@app.command("test-template", rich_help_panel="Simulation")
def try_template(
    example: Annotated[
        str,
        typer.Argument(
            help=(
                "Where your Example is, as module:name. Without a name, every"
                " one in the module."
            )
        ),
    ] = "transactor.simulation.examples",
) -> None:
    """Let every step of a template fail, get lost or stay unclear.

    Then check how it ends.
    """
    import sys

    with errors.needs("simulation"):
        from transactor.simulation import template_checker

    sys.path.insert(0, str(Path.cwd()))
    try:
        examples = template_checker.find_examples(example)
    except (ImportError, ValueError) as error:
        typer.echo(f"Not possible: {error}", err=True)
        raise typer.Exit(1) from error
    failed = 0
    for each in examples:
        typer.echo(f"{each.template.name} version {each.template.version}")
        for trial in template_checker.try_out(each):
            typer.echo(
                f"  {'ok    ' if trial.problem is None else 'FAILED'} "
                f" {trial.name}"
            )
            if trial.problem is not None:
                failed += 1
                typer.echo(f"          {trial.problem}")
    typer.echo(
        f"{failed} problems."
        if failed
        else "Every deal ended completely or not at all."
    )
    if failed:
        raise typer.Exit(1)
