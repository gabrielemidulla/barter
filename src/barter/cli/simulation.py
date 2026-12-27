"""Commands for trying things out before they are real."""

from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer

from barter.cli import errors

if TYPE_CHECKING:
    from barter.simulation.runs import Result

app = typer.Typer()
_PANEL = "Simulation"


@app.command(rich_help_panel=_PANEL)
def simulate(
    file: Annotated[
        Path,
        typer.Argument(
            exists=True, dir_okay=False, help="A scenario, as a YAML file."
        ),
    ],
    *,
    server: Annotated[
        str,
        typer.Option(
            envvar="BARTER_SIMULATION_SERVER",
            help="A Postgres server where this account may create databases.",
        ),
    ],
    change: Annotated[
        list[str],
        typer.Option(
            "--set", help="Another value, as agents.shop.count=5. Repeatable."
        ),
    ] = [],  # noqa: B006
    case: Annotated[
        list[str],
        typer.Option(help="Run only this case of the file. Repeatable."),
    ] = [],  # noqa: B006
    seeds: Annotated[
        str, typer.Option(help="One, such as 1, or several, such as 1-5.")
    ] = "1",
    output: Annotated[
        Path | None,
        typer.Option(help="A folder that gets one folder for each run."),
    ] = None,
    telemetry_url: Annotated[
        str | None,
        typer.Option(
            envvar="BARTER_TELEMETRY_URL",
            help="An OpenTelemetry collector that gets the traces.",
        ),
    ] = None,
    at_once: Annotated[int, typer.Option(min=1)] = 4,
    keep: Annotated[
        bool, typer.Option("--keep", help="Do not delete the databases.")
    ] = False,
) -> None:
    """Let agents trade on a simulated clock, and check the result.

    Each run has a database of its own, which is deleted at the end.
    """
    from signal import SIGTERM, signal
    import sys

    with errors.needs("simulation"):
        from sqlalchemy.exc import ArgumentError, OperationalError
        import yaml

        from barter.connector.errors import ConnectorError
        from barter.simulation import runs, scenario

    def stop(*_: object) -> None:
        """End as Ctrl-C does, so that the databases are deleted."""
        sys.exit(143)

    signal(SIGTERM, stop)
    # A scenario can also name code in the folder where the command runs.
    sys.path.insert(0, str(Path.cwd()))
    try:
        values = {
            path: yaml.safe_load(value)
            for path, _, value in (each.partition("=") for each in change)
        }
        content = scenario.change(scenario.read(file), values)
        planned = runs.plan(file.stem, content, _numbers(seeds), case)
        runs.administer(server, "SELECT 1")
        options = runs.Options(server, output, telemetry_url, keep)
        failed = 0
        for result in runs.run_all(planned, options, at_once):
            _show(result)
            failed += bool(result.problems)
    except (ArgumentError, OperationalError) as error:
        reason = str(error).splitlines()[0]
        typer.echo(
            f"Not possible: cannot use this Postgres server. {reason}", err=True
        )
        raise typer.Exit(1) from error
    except (ValueError, ConnectorError, yaml.YAMLError) as error:
        typer.echo(f"Not possible: {error}", err=True)
        raise typer.Exit(1) from error
    if failed:
        raise typer.Exit(1)


def _numbers(seeds: str) -> range:
    first, _, last = seeds.partition("-")
    try:
        found = range(int(first), int(last or first) + 1)
    except ValueError:
        found = range(0)
    if not found:
        raise ValueError(f"--seeds is a number or two, as 1-5, and not {seeds}")
    return found


def _show(result: "Result") -> None:
    run = result.run
    varied = "".join(f" {path}={value}" for path, value in run.varied.items())
    typer.echo(f"{run.name} seed={run.seed}{varied}")
    # The numbers of each agent in a crowd are only in the output folder.
    crowds = tuple(
        f"{name}-"
        for name, group in run.scenario.agents.items()
        if group.count > 1
    )
    for name, number in sorted(result.numbers.items()):
        if not name.startswith(crowds):
            typer.echo(f"  {name}: {number:g}")
    for problem in result.problems:
        typer.echo(f"  Problem: {problem}", err=True)
    if not result.problems:
        typer.echo("  Everything adds up.")


@app.command("test-template", rich_help_panel=_PANEL)
def try_template(
    example: Annotated[
        str,
        typer.Argument(
            help=(
                "Where your Example is, as module:name. Without a name, every"
                " one in the module."
            )
        ),
    ] = "barter.simulation.template_check.examples",
) -> None:
    """Let every step of a template fail, get lost or stay unclear.

    Then check how it ends.
    """
    import sys

    with errors.needs("simulation"):
        from barter.simulation.template_check import checker

    sys.path.insert(0, str(Path.cwd()))
    try:
        examples = checker.find_examples(example)
    except (ImportError, TypeError, ValueError) as error:
        typer.echo(f"Not possible: {error}", err=True)
        raise typer.Exit(1) from error
    failed = 0
    for each in examples:
        typer.echo(f"{each.template.name} version {each.template.version}")
        for trial in checker.try_out(each):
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
