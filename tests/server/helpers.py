"""Runs a real server on a real Postgres, and talks to it over HTTP."""

from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import re
import socket
import threading
import time
from typing import Any, Literal, Self
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
import httpx2
from joserfc import jwt
from joserfc.jwk import KeySet, OKPKey
from pydantic import JsonValue
import uvicorn

from tests.helpers import (
    ALL_TEMPLATES,
    EXCHANGE,
    NOW,
    OPERATOR_ID,
    CloseListing,
    Listing,
    PaidWork,
    PurchaseOrder,
    Refund,
    UnlockWork,
)
from tests.server.login_provider import LoginProvider
from transactor.protocol import canonical, changes, key_claims, statements
from transactor.protocol import messages as protocol_messages
from transactor.protocol.api import (
    ApproveTransaction,
    ChangeAsset,
    JoinCode,
    Label,
    LoginInfo,
)
from transactor.protocol.canonical import Digest
from transactor.protocol.changes import (
    AddAgent,
    ApproveDeal,
    Change,
    ChangeUnits,
    GiveMandate,
    ReviewDeals,
    Revoke,
)
from transactor.protocol.envelope import Envelope, Suggestion
from transactor.protocol.ids import (
    AgentId,
    PrincipalId,
    ServiceName,
    TransactionId,
)
from transactor.protocol.keys import PrivateKey, PublicKey, Token
from transactor.protocol.messages import (
    Base64,
    FileInfo,
    FileName,
    Message,
    MessageText,
)
from transactor.protocol.statements import AGREEING, StatementKind
from transactor.server.api import app
from transactor.server.api.dependencies import Services
from transactor.server.api.rate_limit import RateLimit
from transactor.server.exchange import Exchange
from transactor.server.logins import LoginPage, Logins
from transactor.server.operations import catalog, people
from transactor.server.storage.database import Database
from transactor.server.template_library import Library

PAYMENTS, FULFILMENT = ServiceName("payments"), ServiceName("fulfilment")
CREDITS_LIMIT: dict[str, JsonValue] = {
    "asset": "credits@prn_operator",
    "per_deal": "9000",
    "per_period": "90000",
}
ADDRESSES = {PAYMENTS: "https://pay.test", FULFILMENT: "https://ship.test"}
ISSUER, AUDIENCE = "https://login.test", "transactor"
ORDER: dict[str, JsonValue] = {
    "item": "sensor",
    "quantity": "50",
    "unit_price": {"amount": "27", "currency": "EUR"},
}

type Answer = httpx2.Response


@dataclass
class Clock:
    now: datetime = NOW

    def __call__(self) -> datetime:
        return self.now

    def advance(self, by: timedelta) -> None:
        self.now += by


@dataclass
class Person:
    """A client with one login."""

    http: httpx2.Client
    login: str
    token: Callable[[str], str]

    def send(
        self, method: str, path: str, body: Mapping[str, Any] | None = None
    ) -> Answer:
        headers = {"Authorization": f"Bearer {self.token(self.login)}"}
        return self.http.request(method, path, json=body, headers=headers)

    def get(self, path: str) -> Any:
        return ok(self.send("GET", path)).json()

    def post(self, path: str, body: Mapping[str, Any]) -> Answer:
        return self.send("POST", path, body)


@dataclass
class Principal(Person):
    id: PrincipalId

    def confirm(self, change: Change) -> Answer:
        """Open the link, log in, read the page and press its first button."""
        page = self.open(change)
        if page.is_error:
            return page
        return as_json(
            self.http.post("/confirm", data={"ticket": tickets(page)[0]})
        )

    def open(self, change: Change) -> Answer:
        """The page that shows the change, or the problem in JSON."""
        started = self.http.get(changes.confirm_link("", change))
        if started.is_error:
            return as_json(started)
        page = self.http.get(
            "/confirm/login", params=logged_in(started, self.token(self.login))
        )
        return as_json(page) if page.is_error else page

    def issue(
        self, asset: str, quantity: str, request: str = "", **more: Any
    ) -> Answer:
        units = {
            "request": request or f"issue-{time.monotonic_ns()}",
            "change": "issue",
            "asset": asset,
            "quantity": quantity,
            "account": "main",
        }
        units = ChangeAsset.model_validate_json(json.dumps(units | more))
        return self.confirm(ChangeUnits(units=units))

    def give_mandate(self, agent: "Trader", **changes: Any) -> None:
        mandate: dict[str, JsonValue] = {
            "templates": list(ALL_TEMPLATES),
            "limits": [
                {"asset": "EUR", "per_deal": "1500", "per_period": "3000"},
                CREDITS_LIMIT,
            ],
            "period": "month",
            "expires_at": "2027-12-26T00:00:00.000000Z",
        }
        given = ok(
            self.confirm(GiveMandate(agent=agent.id, mandate=mandate | changes))
        ).json()
        agent.mandate = Digest(given["Mandate"])

    def revoke(
        self, agent: "Trader", item: Literal["key", "mandate"]
    ) -> Answer:
        return self.confirm(Revoke(agent=agent.id, item=item))

    def approve(self, agent: "Trader", deal: Any) -> Answer:
        wanted = ApproveTransaction(
            transaction=TransactionId(deal["id"]),
            agent=agent.id,
            envelope=agent.hash(deal),
        )
        return self.confirm(ApproveDeal(deal=wanted))

    def waiting(self) -> list[str]:
        """The deals on the page that lists what needs an approval."""
        return re.findall(r"txn_\w+", ok(self.open(ReviewDeals())).text)


@dataclass
class Trader(Person):
    id: AgentId
    key: PrivateKey
    owner: Principal
    mandate: Digest | None = None

    def draft(
        self, template: str, terms: Any, *, request: str = "", **more: Any
    ) -> Answer:
        body: dict[str, Any] = {
            "request": request or f"draft-{time.monotonic_ns()}",
            "template": template,
            "terms": terms,
            "others": {},
        }
        return self.post("/transactions", body | more)

    def order(self, seller: "Trader", **changes: Any) -> Any:
        """Draft a purchase order."""
        link = {"link": changes.pop("link")} if "link" in changes else {}
        return ok(
            self.draft(
                "purchase-order",
                ORDER | changes,
                others={"seller": seller.id},
                **link,
            )
        ).json()

    def hash(self, deal: Any) -> Digest:
        return Envelope.model_validate_json(
            canonical.canonical_json(deal["envelope"])
        ).hash()

    def statement(
        self,
        deal: Any,
        kind: StatementKind,
        suggestion: Suggestion | None = None,
    ) -> Any:
        signed = statements.sign(
            self.key,
            self.hash(deal),
            kind,
            mandate=self.mandate if kind in AGREEING else None,
            suggestion=suggestion.hash() if suggestion else None,
        )
        shown = suggestion.model_dump(mode="json") if suggestion else None
        return {"token": signed.token, "suggestion": shown}

    def sign(
        self,
        deal: Any,
        kind: StatementKind,
        suggestion: Suggestion | None = None,
    ) -> Answer:
        path = f"/transactions/{deal['id']}/statements"
        return self.post(path, self.statement(deal, kind, suggestion))

    def propose(self, deal: Any) -> Answer:
        return self.sign(deal, StatementKind.PROPOSE)

    def accept(self, deal: Any) -> Answer:
        return self.sign(deal, StatementKind.ACCEPT)

    def withdraw(self, deal: Any) -> Answer:
        return self.sign(deal, StatementKind.WITHDRAW)

    def commit(self, deal: Any) -> Answer:
        return self.sign(deal, StatementKind.COMMIT)

    def message(
        self, to: "Trader | AgentId", text: str = "Hello", **more: Any
    ) -> Any:
        """A signed message. `files` are names with what is in them."""
        files: dict[str, bytes] = more.pop("files", {})
        message = Message(
            exchange=more.pop("exchange", EXCHANGE),
            sender=more.pop("sender", self.id),
            recipient=to.id if isinstance(to, Trader) else to,
            sent_at=more.pop("sent_at", NOW),
            text=MessageText(text),
            files=tuple(
                FileInfo.of(FileName(name), data)
                for name, data in files.items()
            ),
            **more,
        )
        token = protocol_messages.sign_message(self.key, message)
        return {
            "token": token,
            "files": [Base64.of(data) for data in files.values()],
        }

    def write(
        self, to: "Trader | AgentId", text: str = "Hello", **more: Any
    ) -> Answer:
        return self.post("/messages", self.message(to, text, **more))

    def news(self, after: Any = None) -> Any:
        mark = "" if after is None else f"?after={after['mark']}"
        return self.get(f"/news{mark}")

    def state(self, deal: Any) -> str:
        return self.get(f"/transactions/{deal['id']}")["state"]

    def balance(self, asset: str, account: str = "main") -> tuple[str, str]:
        """Total and held."""
        for row in self.get("/balances"):
            if (row["asset"].partition("@")[0], row["account"]) == (
                asset,
                account,
            ):
                return row["total"], row["held"]
        return "0", "0"


@dataclass
class World:
    exchange: Exchange
    clock: Clock
    http: httpx2.Client
    provider: OKPKey
    login_provider: LoginProvider

    def token(self, login: str, **changes: Any) -> str:
        return make_token(self.provider, login, **changes)

    @property
    def operator(self) -> Principal:
        return Principal(self.http, "operator", self.token, OPERATOR_ID)

    def principal(self, name: str) -> Principal:
        return Principal(
            self.http,
            name,
            self.token,
            people.add_principal(self.exchange, name),
        )

    def join(self, login: str, key: PrivateKey | None = None) -> JoinCode:
        body: dict[str, Any] = {}
        if key is not None:
            proof = key_claims.claim_key(key, EXCHANGE, login, key.public)
            body = {"key": key.public.model_dump(), "proof": proof}
        return JoinCode(
            ok(
                Person(self.http, login, self.token).post("/joins", body)
            ).json()["code"]
        )

    def trader(
        self, name: str, *, owner: Principal | None = None, **mandate: Any
    ) -> Trader:
        owner = owner or self.principal(f"{name}-owner")
        key, login = PrivateKey.generate(), f"{name}-agent"
        joining = AddAgent(
            name=Label(name), listed=True, code=self.join(login, key)
        )
        added = ok(owner.confirm(joining))
        trader = Trader(
            self.http,
            login,
            self.token,
            AgentId(added.json()["Agent"]),
            key,
            owner,
        )
        owner.give_mandate(trader, **mandate)
        return trader

    def buyer(
        self, name: str = "atlas", budget: str = "5000", **mandate: Any
    ) -> Trader:
        buyer = self.trader(name, **mandate)
        ok(buyer.owner.issue("budget-eur", budget))
        ok(self.operator.issue("credits", "500", owner=buyer.owner.id))
        return buyer

    def seller(self, name: str = "nova", sensors: str = "100") -> Trader:
        seller = self.trader(name)
        ok(seller.owner.issue("sensor", sensors))
        return seller

    def accepted(self, buyer: Trader, seller: Trader, **changes: Any) -> Any:
        deal = buyer.order(seller, **changes)
        ok(buyer.propose(deal))
        ok(seller.accept(deal))
        return deal


def make_token(provider: OKPKey, login: str, **changes: Any) -> str:
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": login,
        "exp": now + 300,
        "auth_time": now,
    }
    claims = {k: v for k, v in (claims | changes).items() if v is not None}
    header = {"alg": "Ed25519", "kid": provider.kid}
    return jwt.encode(header, claims, provider, algorithms=["Ed25519"])


def logged_in(started: httpx2.Response, token: str) -> dict[str, str]:
    """What the login provider sends back after this person has logged in."""
    asked = parse_qs(urlsplit(started.headers["location"]).query)
    return {
        "state": asked["state"][0],
        "code": f"{token}~{asked['code_challenge'][0]}",
    }


def tickets(page: Answer) -> list[str]:
    return re.findall(r'name="ticket" value="([^"]+)"', page.text)


def as_json(page: Answer) -> Answer:
    """What a page says, as if it were an answer of the API."""
    problem = re.search(r'id="problem">([^<]+)<', page.text)
    facts = re.findall(
        r"<dt><bdi>(.*?)</bdi></dt><dd><bdi>(.*?)</bdi></dd>", page.text
    )
    said: dict[str, str] = {"problem": problem[1]} if problem else dict(facts)
    return httpx2.Response(page.status_code, json=said, request=page.request)


def ok(answer: Answer) -> Answer:
    assert answer.is_success, f"{answer.status_code} {answer.text}"
    return answer


def texts(messages: Any) -> list[str]:
    """What messages say, after checking who signed them."""
    return [
        str(
            protocol_messages.open_message(
                Token(each["token"]), PublicKey.model_validate(each["key"])
            ).text
        )
        for each in messages
    ]


def problem(answer: Answer) -> str:
    assert answer.is_client_error, f"{answer.status_code} {answer.text}"
    return answer.json()["problem"]


def together(*actions: Callable[[], Answer]) -> list[Answer]:
    """Send every request at the same moment."""
    gate = threading.Barrier(len(actions))

    def run(kind: Callable[[], Answer]) -> Answer:
        gate.wait()
        return kind()

    with ThreadPoolExecutor(len(actions)) as pool:
        return list(pool.map(run, actions))


def make_exchange(
    database: Database,
    clock: Clock,
    addresses: Mapping[ServiceName, str] | None = None,
) -> Exchange:
    templates = (
        PurchaseOrder(),
        Refund(),
        PaidWork(),
        UnlockWork(),
        Listing(),
        CloseListing(),
    )
    return Exchange(
        id=EXCHANGE,
        operator=OPERATOR_ID,
        key=PrivateKey.generate(),
        database=database,
        library=Library(templates, addresses or ADDRESSES),
        clock=clock,
    )


class Running:
    """Serves an app on a free port, in a thread."""

    def __init__(
        self, app: FastAPI, listening: socket.socket | None = None
    ) -> None:
        self._socket = listening or socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._socket.getsockname()[1]}"
        config = uvicorn.Config(
            app, log_config=None, access_log=False, lifespan="off"
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(
            target=self._server.run, args=([self._socket],)
        )

    def __enter__(self) -> Self:
        self._thread.start()
        while not self._server.started:
            time.sleep(0.005)
        return self

    def __exit__(self, *_: object) -> None:
        self._server.should_exit = True
        self._thread.join()


class RunningServer(Running):
    def __init__(
        self, exchange: Exchange, *, requests_per_second: int = 10_000
    ) -> None:
        self.provider = provider = OKPKey.generate_key("Ed25519", auto_kid=True)
        keys = KeySet([provider])
        listening = socket.create_server(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listening.getsockname()[1]}"
        self.login_provider = LoginProvider(
            f"{url}/login",
            lambda login: make_token(provider, login, auth_time=None),
        )
        self.app = app.create_app(
            Services(
                exchange=exchange,
                login=LoginInfo(
                    issuer=self.login_provider.url, audience=AUDIENCE
                ),
                logins=Logins(ISSUER, AUDIENCE, lambda _: keys),
                login_page=LoginPage(
                    address="https://login.test/page",
                    token_url=f"{self.login_provider.url}/token",
                    client="transactor",
                    public_url=url,
                ),
                rate_limit=RateLimit(requests_per_second),
            ),
            largest_request=100_000,
        )
        self.app.include_router(self.login_provider.router)
        super().__init__(self.app, listening)


def set_up(exchange: Exchange) -> None:
    catalog.publish(exchange)
    people.add_principal(exchange, "operator", operator=True)
