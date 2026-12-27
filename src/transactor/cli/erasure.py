"""Commands that delete personal data."""

from typing import Annotated

import typer

from transactor.cli import exchange as cli_exchange

app = typer.Typer()
_PANEL = "Exchange: personal data"


@app.command(rich_help_panel=_PANEL)
def erase(
    transaction: str,
    early: Annotated[
        bool,
        typer.Option(
            "--early", help="Although it can still be refunded. It then cannot."
        ),
    ] = False,
) -> None:
    """Delete everything readable about one deal that has ended."""
    from transactor.protocol.ids import TransactionId
    from transactor.server.operations import erasure
    from transactor.server.settings import Settings

    with cli_exchange.explain_problems():
        exchange = Settings.load().exchange()
        erasure.erase(exchange, TransactionId(transaction), early=early)
    typer.echo(
        "Erased. The log still shows that this deal happened. The parties keep"
        " their copies."
    )


@app.command(rich_help_panel=_PANEL)
def erase_owner(principal: str) -> None:
    """Delete who a principal is, and stop its agents.

    Erase its deals one by one.
    """
    from transactor.protocol.ids import PrincipalId
    from transactor.server.operations import erasure
    from transactor.server.settings import Settings

    with cli_exchange.explain_problems():
        erasure.erase_owner(Settings.load().exchange(), PrincipalId(principal))
    typer.echo(
        "Erased. Nobody can log in as this owner or its agents any more."
    )
