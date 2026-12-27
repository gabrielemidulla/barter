"""Commands for owners of agents.

Each one only opens a page of the exchange. The owner logs in there, sees what
would change and confirms it, so these commands never hold a login.
"""

from typing import TYPE_CHECKING, Annotated, Literal

import typer

from transactor.cli import errors

if TYPE_CHECKING:
    from transactor.protocol.changes import Change

app = typer.Typer()
_PANEL = "Owner"

Exchange = Annotated[
    str,
    typer.Option(
        envvar="TRANSACTOR_EXCHANGE", help="Such as https://exchange.example"
    ),
]


def _open(exchange: str, change: "Change") -> None:
    from transactor.connector import owner_links

    page = owner_links.link(exchange, change)
    typer.echo(f"Log in and confirm on this page:\n\n  {page}\n")
    typer.launch(page)


@app.command(rich_help_panel=_PANEL)
def give_mandate(
    agent: str,
    exchange: Exchange,
    template: Annotated[
        list[str], typer.Option(help="A kind of deal it may make. Repeatable.")
    ],
    *,
    limit: Annotated[
        list[str],
        typer.Option(
            help=(
                "ASSET:PER_DEAL:PER_PERIOD, such as EUR:500:2000 or"
                " credits@prn_…:50:200. With a fourth number, you are asked"
                " above that amount. Repeatable."
            )
        ),
    ] = [],  # noqa: B006
    period: Annotated[
        Literal["day", "week", "month"], typer.Option()
    ] = "month",
    days: Annotated[
        int, typer.Option(min=1, max=3650, help="How long it lasts.")
    ] = 90,
    counterparty: Annotated[
        list[str], typer.Option(help="Deal only with this owner. Repeatable.")
    ] = [],  # noqa: B006
) -> None:
    """Say what an agent may agree to. Replaces its old mandate."""
    from transactor.connector import owner_links
    from transactor.protocol.ids import AgentId

    with errors.shown():
        _open(
            exchange,
            owner_links.mandate(
                AgentId(agent),
                templates=template,
                limits=limit,
                period=period,
                days=days,
                counterparties=counterparty,
            ),
        )


@app.command(rich_help_panel=_PANEL)
def approve(exchange: Exchange) -> None:
    """See the deals that wait for you, and approve them one by one."""
    from transactor.protocol.changes import ReviewDeals

    with errors.shown():
        _open(exchange, ReviewDeals())


@app.command(rich_help_panel=_PANEL)
def revoke(
    agent: str,
    exchange: Exchange,
    key: Annotated[
        bool, typer.Option("--key/--mandate", help="What to revoke.")
    ],
) -> None:
    """Stop an agent at once, and cancel its open deals."""
    from transactor.protocol.changes import Revoke
    from transactor.protocol.ids import AgentId

    with errors.shown():
        _open(
            exchange,
            Revoke(agent=AgentId(agent), item="key" if key else "mandate"),
        )


@app.command(rich_help_panel=_PANEL)
def issue(
    asset: str,
    quantity: str,
    exchange: Exchange,
    account: Annotated[str, typer.Option()] = "main",
    owner: Annotated[
        str | None, typer.Option(help="Only the operator can name another.")
    ] = None,
) -> None:
    """Add units of an asset, such as new stock or budget."""
    from transactor.connector import owner_links

    with errors.shown():
        _open(
            exchange,
            owner_links.units("issue", asset, quantity, account, owner),
        )


@app.command(rich_help_panel=_PANEL)
def remove(
    asset: str,
    quantity: str,
    exchange: Exchange,
    account: Annotated[str, typer.Option()] = "main",
) -> None:
    """Take units of an asset away, such as broken stock."""
    from transactor.connector import owner_links

    with errors.shown():
        _open(
            exchange,
            owner_links.units("remove", asset, quantity, account, None),
        )


@app.command(rich_help_panel=_PANEL)
def add_stock_system(code: str, exchange: Exchange) -> None:
    """Let a system of yours change your units without asking you."""
    from transactor.protocol.api import JoinCode
    from transactor.protocol.changes import AddStockSystem

    with errors.shown():
        _open(exchange, AddStockSystem(code=JoinCode(code)))


@app.command(rich_help_panel=_PANEL)
def remove_stock_system(login: str, exchange: Exchange) -> None:
    """Take that right away again."""
    from transactor.protocol.api import Label
    from transactor.protocol.changes import RemoveStockSystem

    with errors.shown():
        _open(exchange, RemoveStockSystem(login=Label(login)))
