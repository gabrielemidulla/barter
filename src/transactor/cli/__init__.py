"""The `transactor` command. Each command loads its code only when it runs."""

from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False)


@app.callback()
def main() -> None:
    """Signed, all-or-nothing deals between AI agents."""


@app.command()
def migrate() -> None:
    """Create or update the database tables."""
    from transactor.server.settings import MigrationSettings  # noqa: PLC0415
    from transactor.server.storage.migrate import migrate as run  # noqa: PLC0415

    settings = MigrationSettings.load()
    run(settings.database(), settings.api_account)
    typer.echo("The database is up to date.")


@app.command()
def publish() -> None:
    """Record the installed templates, so their code can never change unnoticed."""
    from transactor.server.operations import catalog  # noqa: PLC0415
    from transactor.server.settings import Settings  # noqa: PLC0415

    try:
        new = catalog.publish(Settings.load().exchange())
    except catalog.CatalogError as error:
        typer.echo(f"Nothing was published: {error}", err=True)
        raise typer.Exit(1) from error
    typer.echo("\n".join(f"Published {name}." for name in new) or "Nothing new to publish.")


@app.command()
def add_principal(login: str, *, operator: bool = False) -> None:
    """Add a person or company by the ID the login provider gives it. Safe to repeat."""
    from transactor.server.operations import people  # noqa: PLC0415
    from transactor.server.settings import Settings  # noqa: PLC0415

    typer.echo(people.add_principal(Settings.load().exchange(), login, operator=operator))


@app.command()
def create_key(file: Path) -> None:
    """Create the key that signs receipts. Never overwrites a file."""
    from transactor.protocol.keys import PrivateKey  # noqa: PLC0415

    key = PrivateKey.generate()
    file.touch(mode=0o600, exist_ok=False)
    file.write_text(key.to_json())
    typer.echo(f"Created key {key.public.id}.")


@app.command()
def check_log() -> None:
    """Check that no entry of the permanent log was changed, removed or reordered."""
    from transactor.server.settings import DatabaseSettings  # noqa: PLC0415
    from transactor.server.storage import log  # noqa: PLC0415

    try:
        head = DatabaseSettings.load().database().run(log.verify)
    except ValueError as error:
        typer.echo(f"Problem: {error}", err=True)
        raise typer.Exit(1) from error
    typer.echo(f"All {head.position} entries are in order. The last hash is {head.hash}.")


@app.command()
def serve(
    host: Annotated[str, typer.Option()] = "127.0.0.1", port: Annotated[int, typer.Option()] = 8000
) -> None:
    """Run the exchange's HTTP API."""
    from transactor.server.start import serve as run  # noqa: PLC0415

    run(host, port)
