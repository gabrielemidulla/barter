"""The page where an owner logs in, sees a change and confirms it.

1. A link names the change. The browser goes on to the login provider.
2. The provider sends it back. The exchange shows what the change would do.
3. The owner presses the button. Only this step changes anything.

The button carries a ticket signed by the exchange: this person, this change, a
few minutes. Nobody else can create one, and it can only be read from the page
itself.
"""

from datetime import timedelta
from pathlib import Path
import re
import secrets
from typing import Annotated
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, Query, Request
from jinja2 import Environment, FileSystemLoader
from starlette.responses import HTMLResponse, RedirectResponse, Response

from transactor.protocol import changes
from transactor.protocol.base import Struct, Timestamp
from transactor.protocol.changes import Change
from transactor.protocol.ids import PrincipalId
from transactor.protocol.keys import InvalidSignatureError, Token
from transactor.server import errors
from transactor.server.api.dependencies import Services, TheServices
from transactor.server.errors import ProblemError
from transactor.server.exchange import NotConfirmedError
from transactor.server.logins import LoginError, ProviderError
from transactor.server.operations import confirmations, people

router = APIRouter(prefix="/confirm", include_in_schema=False)

_PURPOSE = "transactor-confirmation+jws"
_VALID_FOR = timedelta(minutes=5)
_LOG_IN_WITHIN = 600
_STATE = re.compile(r"[0-9A-Za-z_-]{43}")
_pages = Environment(
    loader=FileSystemLoader(Path(__file__).parent), autoescape=True
)


class _Ticket(Struct):
    login: str
    change: Change
    expires_at: Timestamp


@router.get("")
def start(
    services: TheServices, change: Annotated[str, Query()] = ""
) -> Response:
    """Send the owner's browser from a link on to the login provider."""
    try:
        changes.read_change(change)
    except ValueError:
        return _problem(
            errors.invalid("This link is not complete. Ask for a new one.")
        )
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    page = services.login_page
    answer = RedirectResponse(page.link(state, verifier), status_code=303)
    answer.set_cookie(
        _cookie(state),
        f"{verifier}.{change}",
        max_age=_LOG_IN_WITHIN,
        path="/",
        secure=page.public_url.startswith("https://"),
        httponly=True,
        samesite="lax",
    )
    return answer


@router.get("/login")
def after_login(
    request: Request,
    services: TheServices,
    state: Annotated[str, Query()] = "",
    code: Annotated[str, Query()] = "",
) -> Response:
    """Show what the change would do, with a button to confirm it."""
    # The cookie shows that this browser opened the link, and not somebody
    # else's.
    kept = (
        request.cookies.get(_cookie(state)) if _STATE.fullmatch(state) else None
    )
    if kept is None:
        # Somebody else may have started this login and hope to finish it with
        # this address.
        services.login_page.waste(code)
        return _problem(
            ProblemError(
                400,
                "expired",
                "This page has expired. Open the link again. If you did not"
                " open a link here yourself, somebody may be trying to use your"
                " login: tell nobody this address.",
            )
        )
    verifier, _, text = kept.partition(".")
    try:
        login, principal = _log_in(services, code, verifier)
        questions = confirmations.review(
            services.exchange, principal, changes.read_change(text)
        )
    except ProblemError as error:
        return _problem(error)
    except ValueError:
        return _problem(
            errors.invalid("This link is not complete. Ask for a new one.")
        )
    exchange = services.exchange
    expires_at = exchange.clock() + _VALID_FOR
    asked = [
        (
            question,
            exchange.key.sign(
                _Ticket(
                    login=login, change=question.change, expires_at=expires_at
                ),
                _PURPOSE,
            ),
        )
        for question in questions
    ]
    answer = _page(
        200,
        title="Confirm",
        asked=asked,
        exchange=exchange.id,
        principal=principal,
    )
    answer.delete_cookie(_cookie(state), path="/")
    return answer


async def _body(request: Request) -> bytes:
    return await request.body()


def _read_form(body: bytes) -> dict[str, list[str]]:
    """Raises ValueError for anything that our own page would not send."""
    return parse_qs(body.decode("ascii"), max_num_fields=5)


@router.post("")
def confirm(
    services: TheServices, body: Annotated[bytes, Depends(_body)]
) -> Response:
    """Carry out the change that the owner confirmed with the button."""
    exchange = services.exchange
    try:
        [text] = _read_form(body).get("ticket", [""])
        ticket = exchange.key.public.open(Token(text), _Ticket, _PURPOSE)
    except (ValueError, InvalidSignatureError):
        return _problem(
            errors.invalid("This page is not complete. Open the link again.")
        )
    if ticket.expires_at <= exchange.clock():
        return _problem(
            ProblemError(
                400, "expired", "This page has expired. Open the link again."
            )
        )
    try:
        principal = _principal(services, ticket.login)
        done = confirmations.carry_out(exchange, principal, ticket.change)
    except NotConfirmedError as error:
        return _page(
            error.status, title="Done, but not confirmed", problem=error
        )
    except ProblemError as error:
        return _problem(error)
    return _page(200, title=done.title, done=done)


def _log_in(
    services: Services, code: str, verifier: str
) -> tuple[str, PrincipalId]:
    if not code:
        raise ProblemError(
            400, "login-needed", "You did not log in. Nothing was changed."
        )
    try:
        login = services.logins.check(
            services.login_page.finish(code, verifier)
        )
    except LoginError as error:
        title = "The login did not work. Open the link again."
        raise ProblemError(401, "login-needed", title) from error
    except ProviderError as error:
        title = "Logins cannot be checked right now. Try again in a moment."
        raise ProblemError(503, "busy", title) from error
    if not login.fresh:
        raise ProblemError(
            403, "log-in-again", "Log in again to confirm this change."
        )
    return login.subject, _principal(services, login.subject)


def _principal(services: Services, login: str) -> PrincipalId:
    principal = people.who_is(services.exchange, login)
    if principal is None:
        title = f"This login is not an owner here. Its ID is {login}."
        raise ProblemError(403, "not-registered", title)
    return principal


def _cookie(state: str) -> str:
    return f"confirm-{state}"


def _problem(error: ProblemError) -> Response:
    return _page(error.status, title="Nothing was changed", problem=error)


def _page(status: int, **values: object) -> Response:
    nonce = secrets.token_urlsafe(16)
    policy = (
        f"default-src 'none'; style-src 'nonce-{nonce}'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    )
    return HTMLResponse(
        _pages.get_template("confirm.html").render(values, nonce=nonce),
        status_code=status,
        headers={
            "Content-Security-Policy": policy,
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )
