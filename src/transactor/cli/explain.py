"""Shows mistakes in one plain sentence."""

from collections.abc import Generator
from contextlib import contextmanager

import typer


@contextmanager
def explain() -> Generator[None]:
    from transactor.connector.problems import ConnectorError  # noqa: PLC0415

    try:
        yield
    except (ConnectorError, ValueError) as error:
        typer.echo(f"Not possible: {error}", err=True)
        raise typer.Exit(1) from error
