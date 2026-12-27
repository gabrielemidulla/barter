"""How an agent gets its keys, and later new ones."""

import time
from collections.abc import Callable

import httpx2

from transactor.connector.client import Client
from transactor.connector.home import Home, Known
from transactor.connector.login import Login, check_address, register
from transactor.connector.problems import ConnectorError, ExchangeError
from transactor.protocol.api import AgentInfo, Label, ReplaceKey, RequestJoin
from transactor.protocol.changes import AddAgent, ReplaceLostKey, confirm_link
from transactor.protocol.ids import KeyId
from transactor.protocol.key_claims import claim_key

_CODE_LASTS = 15 * 60
_ASK_EVERY = 2.0


def join(
    home: Home,
    http: httpx2.Client,
    exchange_url: str,
    name: Label,
    *,
    listed: bool,
    say: Callable[[str], None],
    permission: str | None = None,
    login_client: str | None = None,
    wait_seconds: float = _CODE_LASTS,
) -> AgentInfo:
    """Safe to run again if it was interrupted. It keeps the same keys."""
    known = _meet(
        home, http, exchange_url, name=name, permission=permission, login_client=login_client
    )
    login = Login(http, known.login_issuer, known.login_client, home.login_key())
    client = Client(http, known.exchange_url, login)
    me = _me(client)
    if me is None:
        key = home.first_signing_key()
        proof = claim_key(key, known.exchange, login.subject(), key.public)
        asked = client.join(RequestJoin(key=key.public, proof=proof))
        if asked.key != key.public.id:
            raise ConnectorError("The exchange answered with another key. Do not continue.")
        link = confirm_link(known.exchange_url, AddAgent(code=asked.code, name=name, listed=listed))
        say(
            f"This agent needs an owner. Its owner opens this link, logs in and compares:\n\n"
            f"  {link}\n\n  Code: {asked.code}\n  Key:  {key.public.id}\n\nWaiting..."
        )
        me = _wait_for_owner(client, wait_seconds)
    home.signing_key()  # Says what to do if it was lost.
    home.remember(known.model_copy(update={"agent": me}))
    return me


def _meet(
    home: Home,
    http: httpx2.Client,
    exchange_url: str,
    *,
    name: Label,
    permission: str | None,
    login_client: str | None,
) -> Known:
    url = check_address(exchange_url)
    known = home.known()
    if known is not None:
        if known.exchange_url != url:
            raise ConnectorError(
                f"The agent in {home.folder} belongs to {known.exchange_url}. "
                "Use another --home for another exchange."
            )
        return known
    info = Client(http, url).exchange()
    client = login_client or register(http, info.login.issuer, name, home.login_key(), permission)
    known = Known(
        exchange_url=url,
        exchange=info.id,
        exchange_key=info.key,
        login_issuer=info.login.issuer,
        login_client=client,
    )
    home.remember(known)
    return known


def _me(client: Client) -> AgentInfo | None:
    try:
        return client.me()
    except ExchangeError as error:
        if error.problem == "not-registered":
            return None
        raise


def _wait_for_owner(client: Client, seconds: float) -> AgentInfo:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        time.sleep(min(_ASK_EVERY, seconds))
        me = _me(client)
        if me is not None:
            return me
    raise ConnectorError("Nobody added this agent in time. Run the same command for a new code.")


def replace_key(home: Home, http: httpx2.Client) -> KeyId:
    """A routine change. If it was interrupted, running it again finishes it."""
    known, _, login = _joined(home, http)
    old, new, subject = home.signing_key(), home.next_signing_key(), login.subject()
    Client(http, known.exchange_url, login).replace_key(
        ReplaceKey(
            key=new.public,
            proof=claim_key(new, known.exchange, subject, new.public),
            approval=claim_key(old, known.exchange, subject, new.public),
        )
    )
    home.use_next_signing_key()
    return new.public.id


def replace_lost_key(
    home: Home,
    http: httpx2.Client,
    *,
    say: Callable[[str], None],
    wait_seconds: float = _CODE_LASTS,
) -> KeyId:
    """The owner confirms the new key, because the old one is gone or in the wrong hands."""
    known, me, login = _joined(home, http)
    client, subject = Client(http, known.exchange_url, login), login.subject()
    # A key from an unfinished change may be stolen or already retired, so start afresh.
    home.forget_next_signing_key()
    new = home.next_signing_key()
    proof = claim_key(new, known.exchange, subject, new.public)
    change = ReplaceLostKey(agent=me.id, key=new.public, proof=proof)
    say(
        "The agent's owner opens this link, logs in and compares the key:\n\n"
        f"  {confirm_link(known.exchange_url, change)}\n\n  Key: {new.public.id}\n\nWaiting..."
    )
    # The new key cannot approve itself, so the exchange says yes only once the owner did.
    # The old key is never used here: that would keep the deals that a thief signed with it.
    question = ReplaceKey(key=new.public, proof=proof, approval=proof)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        time.sleep(min(_ASK_EVERY, wait_seconds))
        try:
            client.replace_key(question)
        except ExchangeError as error:
            if error.problem != "wrong-signature":
                raise
        else:
            home.use_next_signing_key()
            return new.public.id
    raise ConnectorError("Nobody confirmed the new key in time. Run the same command again.")


def _joined(home: Home, http: httpx2.Client) -> tuple[Known, AgentInfo, Login]:
    known = home.known()
    if known is None or known.agent is None:
        raise ConnectorError("This agent has not joined an exchange yet. Run: transactor join")
    return known, known.agent, Login(http, known.login_issuer, known.login_client, home.login_key())
