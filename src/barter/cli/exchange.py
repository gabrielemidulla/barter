"""Commands for whoever runs an exchange."""

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from barter.cli import errors

app = typer.Typer()

_PRETENDED = ("payments", "fulfilment")


@app.command(rich_help_panel="Exchange")
def migrate() -> None:
    """Create or update the database tables."""
    from barter.server.settings import MigrationSettings
    from barter.server.storage import migrate as storage_migrate

    with explain_problems():
        settings = MigrationSettings.load()
        storage_migrate.migrate(settings.database(), settings.api_account)
    typer.echo("The database is up to date.")


@app.command(rich_help_panel="Exchange")
def publish() -> None:
    """Record the installed templates.

    This way, their code can never change unnoticed.
    """
    from barter.server.operations import catalog
    from barter.server.settings import Settings

    with explain_problems():
        new = catalog.publish(Settings.load().exchange())
    typer.echo(
        "\n".join(f"Published {name}." for name in new)
        or "Nothing new to publish."
    )


@app.command(rich_help_panel="Exchange")
def add_principal(
    login: str,
    *,
    operator: bool = False,
    restored: Annotated[
        str | None,
        typer.Option(help="The ID of one that a recovery brought back."),
    ] = None,
) -> None:
    """Add a person or company by the ID the login provider gives it.

    Safe to repeat.
    """
    from barter.protocol.ids import PrincipalId
    from barter.server.operations import people
    from barter.server.settings import Settings

    with explain_problems():
        principal = people.add_principal(
            Settings.load().exchange(),
            login,
            operator=operator,
            restored=None if restored is None else PrincipalId(restored),
        )
    typer.echo(principal)


@app.command(rich_help_panel="Exchange")
def create_key(file: Path) -> None:
    """Create the key that signs receipts. Never overwrites a file."""
    from barter.protocol.keys import PrivateKey

    with errors.shown():
        key = PrivateKey.generate()
        file.touch(mode=0o600, exist_ok=False)
        file.write_text(key.to_json())
    typer.echo(f"Created key {key.public.id}.")


@app.command(rich_help_panel="Exchange")
def replace_receipt_key(file: Path) -> None:
    """Let the current receipt key sign a new one.

    Then put the new file in its place.
    """
    from barter.protocol.keys import PrivateKey
    from barter.server.operations import recovery
    from barter.server.settings import Settings

    with explain_problems():
        new = PrivateKey.from_json(file.read_text()).public
        recovery.replace_receipt_key(Settings.load().exchange(), new)
    typer.echo(
        f"{new.id} is the next key. Now give {file} to the API and the workers"
        " as their receipt key and restart them. Receipts of the old key stay"
        " valid."
    )


@app.command(rich_help_panel="Exchange")
def check_log() -> None:
    """Check the permanent log.

    No entry may be changed, removed or reordered.
    """
    from barter.server.settings import DatabaseSettings
    from barter.server.storage import log

    with explain_problems():
        database = DatabaseSettings.load().database()
    try:
        head = database.run(log.verify)
    except ValueError as error:
        typer.echo(f"Problem: {error}", err=True)
        raise typer.Exit(1) from error
    typer.echo(
        f"All {head.position} entries are in order. The last hash is"
        f" {head.hash}."
    )


@app.command(rich_help_panel="Exchange")
def serve(
    host: Annotated[str, typer.Option()] = "127.0.0.1",
    port: Annotated[int, typer.Option()] = 8000,
) -> None:
    """Run the exchange's HTTP API."""
    from barter.server import main

    with explain_problems():
        main.serve(host, port)


@app.command(rich_help_panel="Exchange")
def worker() -> None:
    """Carry out what commits do at outside services.

    Also cancel deals that expire.
    """
    from barter.server import main

    with explain_problems():
        main.work()


@app.command(rich_help_panel="Exchange")
def show(transaction: Annotated[str | None, typer.Argument()] = None) -> None:
    """Show which deals need you, or everything about one deal."""
    from barter.protocol.ids import TransactionId
    from barter.server.operations import overview
    from barter.server.settings import Settings

    with explain_problems():
        exchange = Settings.load().exchange()
        if transaction is None:
            typer.echo(overview.summary(exchange))
        else:
            typer.echo(overview.details(exchange, TransactionId(transaction)))


@app.command(rich_help_panel="Exchange")
def settle(
    transaction: str,
    step: str,
    done: Annotated[
        bool, typer.Option("--done/--failed", help="What really happened.")
    ],
    *,
    reference: Annotated[
        str | None,
        typer.Option(help="What the service calls it, such as a payment ID."),
    ] = None,
    no_reference: Annotated[
        bool,
        typer.Option(
            "--no-reference",
            help="There is none, so it can't be refunded here.",
        ),
    ] = False,
    reason: Annotated[
        str | None,
        typer.Option(
            help="Why it failed. Every party of the deal can read it."
        ),
    ] = None,
) -> None:
    """Record what became of a step the exchange could not find out itself."""
    from barter.protocol.ids import TransactionId
    from barter.server.operations import committing
    from barter.server.settings import Settings

    if (
        done
        and not step.endswith("-undo")
        and (reference is None) != no_reference
    ):
        raise typer.BadParameter("Give either --reference or --no-reference.")
    if not done and (reference is not None or no_reference):
        raise typer.BadParameter("A step that failed has no reference.")
    if done and reason is not None:
        raise typer.BadParameter("Only a step that failed has a reason.")
    with explain_problems():
        exchange = Settings.load().exchange()
        committing.settle(
            exchange,
            TransactionId(transaction),
            step,
            done=done,
            reference=reference,
            reason=reason,
        )
    typer.echo("Recorded. The worker continues from here.")


@app.command(rich_help_panel="Exchange")
def ask_again(transaction: str) -> None:
    """Let the worker ask a service once more about the step that is stuck."""
    from barter.protocol.ids import TransactionId
    from barter.server.operations import committing
    from barter.server.settings import Settings

    with explain_problems():
        committing.ask_again(
            Settings.load().exchange(), TransactionId(transaction)
        )
    typer.echo("The worker will ask again.")


@app.command(rich_help_panel="Exchange")
def disable_template(name: str, version: int) -> None:
    """Refuse new deals of one template version and cancel its open ones."""
    from barter.protocol.ids import TemplateName
    from barter.server.operations import catalog
    from barter.server.settings import Settings

    with explain_problems():
        cancelled = catalog.disable(
            Settings.load().exchange(), TemplateName(name), version
        )
    typer.echo(f"Disabled. {cancelled} open deals were cancelled.")


@app.command(rich_help_panel="Exchange")
def fake_services(
    host: Annotated[str, typer.Option()] = "127.0.0.1",
    port: Annotated[int, typer.Option()] = 8001,
    names: Annotated[
        list[str] | None,
        typer.Argument(help="What the services are called."),
    ] = None,
) -> None:
    """Pretend to be payments, fulfilment or others. For development only."""
    import uvicorn

    from barter.protocol.ids import ServiceName
    from barter.simulation import fake_services as simulation_fake_services
    from barter.simulation.fake_services import FakeService

    uvicorn.run(
        simulation_fake_services.create_app(
            {
                name: FakeService(name)
                for name in map(ServiceName, names or _PRETENDED)
            }
        ),
        host=host,
        port=port,
    )


@contextmanager
def explain_problems() -> Generator[None]:
    """One plain sentence instead of a traceback.

    For mistakes an operator can make.
    """
    from barter.server.errors import ProblemError
    from barter.server.exchange import NotConfirmedError
    from barter.server.operations.catalog import CatalogError

    try:
        yield
    except NotConfirmedError as error:
        typer.echo(f"Done, but not confirmed: {error}", err=True)
        raise typer.Exit(1) from error
    except (ProblemError, CatalogError, ValueError, OSError) as error:
        typer.echo(f"Not possible: {error}", err=True)
        raise typer.Exit(1) from error
