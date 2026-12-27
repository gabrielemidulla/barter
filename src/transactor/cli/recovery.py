"""What to do after a backup was restored, or a second copy took over."""

from typing import Annotated

import typer

from transactor.cli import exchange as cli_exchange

app = typer.Typer()
_commands = typer.Typer(no_args_is_help=True)
app.add_typer(
    _commands,
    name="recover",
    help=(
        "Put back what a restored database lost. In order: start, status,"
        " finish."
    ),
    rich_help_panel="Exchange",
)


@_commands.command()
def start(
    without_list: Annotated[
        bool,
        typer.Option(
            "--without-list", help="Go on although there is no recovery list."
        ),
    ] = False,
) -> None:
    """Repeat lost revocations and erasures.

    Also let agents hand in their receipts.
    """
    from transactor.server.operations import recovery
    from transactor.server.settings import Settings

    with cli_exchange.explain_problems():
        settings = Settings.load()
        lost = settings.lost_entries()
        if lost is None and not without_list:
            raise ValueError(
                "TRANSACTOR_RECOVERY_LIST does not name the recovery list"
            )
        repeated = recovery.start(settings.exchange(), lost)
    typer.echo(
        f"Started. {repeated} lost revocations and erasures were repeated."
    )
    typer.echo(
        "Agents now hand in what they kept, as soon as their connectors run."
    )
    typer.echo("Look at it with: transactor recover status")


@_commands.command()
def status() -> None:
    """Enter the receipts that arrived.

    Also ask the outside services, and show what is left.
    """
    from transactor.server.settings import WorkerSettings
    from transactor.server.worker import recovery as worker_recovery

    with cli_exchange.explain_problems():
        settings = WorkerSettings.load()
        report = worker_recovery.go_on(settings.exchange(), settings.adapters())
    typer.echo(str(report))
    if report.is_done:
        typer.echo(
            "Wait until every agent has had time to answer. Then: transactor"
            " recover finish"
        )


@_commands.command()
def finish(
    despite_problems: Annotated[
        bool,
        typer.Option(
            "--despite-problems", help="You have looked into every one of them."
        ),
    ] = False,
) -> None:
    """Do the same once more, then open the exchange again."""
    from transactor.server.settings import WorkerSettings
    from transactor.server.worker import recovery as worker_recovery

    with cli_exchange.explain_problems():
        settings = WorkerSettings.load()
        exchange = settings.exchange()
        report = worker_recovery.go_on(
            exchange,
            settings.adapters(),
            last=True,
            without_units=despite_problems,
        )
        typer.echo(str(report))
        if not report.is_done and not despite_problems:
            raise ValueError(
                "the exchange stays closed until you have looked into these"
                " problems"
            )
        worker_recovery.finish(exchange, report)
    typer.echo(
        "The exchange is open. Ask every owner to check their mandates and"
        " balances."
    )
