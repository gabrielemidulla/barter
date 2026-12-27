"""Shows mistakes in one plain sentence."""

from collections.abc import Generator
from contextlib import contextmanager

import typer


@contextmanager
def shown() -> Generator[None]:
    """Ends the command with one sentence if the connector reports a mistake.

    Raises:
        typer.Exit: On a `ConnectorError` or `ValueError`.
    """
    from transactor.connector.errors import ConnectorError

    try:
        yield
    except (ConnectorError, ValueError) as error:
        typer.echo(f"Not possible: {error}", err=True)
        raise typer.Exit(1) from error


@contextmanager
def needs(extra: str) -> Generator[None]:
    """For imports that need an optional part of the package.

    They only work if this part was installed too.
    """
    try:
        yield
    except ModuleNotFoundError as error:
        typer.echo(
            f"Not possible: install transactor[{extra}] first ({error}).",
            err=True,
        )
        raise typer.Exit(1) from error
