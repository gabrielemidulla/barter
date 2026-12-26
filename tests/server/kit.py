"""Runs a real server on a real Postgres, and talks to it over HTTP."""

import socket
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Self

import httpx
import uvicorn
from fastapi import FastAPI
from joserfc import jwt
from joserfc.jwk import KeySet, OKPKey
from pydantic import JsonValue

from tests.kit import (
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
from transactor.protocol.canonical import Digest, canonical_json
from transactor.protocol.envelope import Envelope, Suggestion
from transactor.protocol.ids import AgentId, PrincipalId, ServiceName
from transactor.protocol.key_claims import claim_key
from transactor.protocol.keys import PrivateKey
from transactor.protocol.statements import COMMITTING_ACTIONS, Action, sign
from transactor.server.api.app import create_app
from transactor.server.api.callers import Services
from transactor.server.api.limits import RateLimit
from transactor.server.exchange import Exchange
from transactor.server.library import Library
from transactor.server.logins import Logins
from transactor.server.operations import catalog, people
from transactor.server.storage.database import Database

PAYMENTS, FULFILMENT = ServiceName("payments"), ServiceName("fulfilment")
ADDRESSES = {PAYMENTS: "https://pay.test", FULFILMENT: "https://ship.test"}
ISSUER, AUDIENCE = "https://login.test", "transactor"
ORDER: dict[str, JsonValue] = {
    "item": "sensor",
    "quantity": "50",
    "unit_price": {"amount": "27", "currency": "EUR"},
}

type Answer = httpx.Response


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

    http: httpx.Client
    login: str
    token: Callable[[str], str]

    def send(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> Answer:
        headers = {"Authorization": f"Bearer {self.token(self.login)}"}
        return self.http.request(method, path, json=body, headers=headers)

    def get(self, path: str) -> Any:
        return ok(self.send("GET", path)).json()

    def post(self, path: str, body: Mapping[str, Any]) -> Answer:
        return self.send("POST", path, body)


@dataclass
class Principal(Person):
    id: PrincipalId

    def issue(self, asset: str, quantity: str, request: str = "", **more: Any) -> Answer:
        body = {
            "request": request or f"issue-{time.monotonic_ns()}",
            "change": "issue",
            "asset": asset,
            "quantity": quantity,
            "account": "main",
        }
        return self.post("/assets", body | more)

    def give_mandate(self, agent: "Trader", **changes: Any) -> None:
        mandate = {
            "templates": list(ALL_TEMPLATES),
            "limits": [{"currency": "EUR", "per_deal": "1500", "per_period": "3000"}],
            "period": "month",
            "expires_at": "2027-12-26T00:00:00.000000Z",
        }
        path = f"/agents/{agent.id}/mandate"
        agent.mandate = Digest(
            ok(self.send("PUT", path, {"mandate": mandate | changes})).json()["hash"]
        )

    def approve(self, agent: "Trader", deal: Any) -> Answer:
        body = {"agent": agent.id, "transaction": deal["id"], "envelope": agent.hash(deal)}
        return self.post("/approvals", body)


@dataclass
class Trader(Person):
    id: AgentId
    key: PrivateKey
    owner: Principal
    mandate: Digest | None = None

    def draft(self, template: str, terms: Any, *, request: str = "", **more: Any) -> Answer:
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
            self.draft("purchase-order", ORDER | changes, others={"seller": seller.id}, **link)
        ).json()

    def hash(self, deal: Any) -> Digest:
        return Envelope.model_validate_json(canonical_json(deal["envelope"])).hash()

    def statement(self, deal: Any, action: Action, suggestion: Suggestion | None = None) -> Any:
        signed = sign(
            self.key,
            self.hash(deal),
            action,
            mandate=self.mandate if action in COMMITTING_ACTIONS else None,
            suggestion=suggestion.hash() if suggestion else None,
        )
        shown = suggestion.model_dump(mode="json") if suggestion else None
        return {"token": signed.token, "suggestion": shown}

    def sign(self, deal: Any, action: Action, suggestion: Suggestion | None = None) -> Answer:
        path = f"/transactions/{deal['id']}/statements"
        return self.post(path, self.statement(deal, action, suggestion))

    def propose(self, deal: Any) -> Answer:
        return self.sign(deal, Action.PROPOSE)

    def accept(self, deal: Any) -> Answer:
        return self.sign(deal, Action.ACCEPT)

    def withdraw(self, deal: Any) -> Answer:
        return self.sign(deal, Action.WITHDRAW)

    def commit(self, deal: Any) -> Answer:
        return self.sign(deal, Action.COMMIT)

    def state(self, deal: Any) -> str:
        return self.get(f"/transactions/{deal['id']}")["state"]

    def balance(self, asset: str, account: str = "main") -> tuple[str, str]:
        """Total and held."""
        for row in self.get("/balances"):
            if (row["asset"], row["account"]) == (asset, account):
                return row["total"], row["held"]
        return "0", "0"


@dataclass
class World:
    exchange: Exchange
    clock: Clock
    http: httpx.Client
    provider: OKPKey
    names: dict[str, int] = field(default_factory=dict[str, int])

    def token(self, login: str, **changes: Any) -> str:
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": login,
            "exp": now + 300,
            "auth_time": now,
        }
        claims = {k: v for k, v in (claims | changes).items() if v is not None}
        header = {"alg": "Ed25519", "kid": self.provider.kid}
        return jwt.encode(header, claims, self.provider, algorithms=["Ed25519"])

    @property
    def operator(self) -> Principal:
        return Principal(self.http, "operator", self.token, OPERATOR_ID)

    def principal(self, name: str) -> Principal:
        body = {"login": name}
        added = ok(self.operator.post("/principals", body)).json()
        return Principal(self.http, name, self.token, PrincipalId(added["id"]))

    def join(self, login: str, key: PrivateKey | None = None) -> str:
        body: dict[str, Any] = {}
        if key is not None:
            proof = claim_key(key, EXCHANGE, login, key.public)
            body = {"key": key.public.model_dump(), "proof": proof}
        return ok(Person(self.http, login, self.token).post("/joins", body)).json()["code"]

    def trader(self, name: str, *, owner: Principal | None = None, **mandate: Any) -> Trader:
        owner = owner or self.principal(f"{name}-owner")
        key, login = PrivateKey.generate(), f"{name}-agent"
        body = {"name": name, "listed": True, "code": self.join(login, key)}
        added = ok(owner.post("/agents", body)).json()
        trader = Trader(self.http, login, self.token, AgentId(added["id"]), key, owner)
        owner.give_mandate(trader, **mandate)
        return trader

    def buyer(self, name: str = "atlas", budget: str = "5000", **mandate: Any) -> Trader:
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


def ok(answer: Answer) -> Answer:
    assert answer.is_success, f"{answer.status_code} {answer.text}"
    return answer


def problem(answer: Answer) -> str:
    assert answer.is_client_error, f"{answer.status_code} {answer.text}"
    return answer.json()["problem"]


def together(*actions: Callable[[], Answer]) -> list[Answer]:
    """Send every request at the same moment."""
    gate = threading.Barrier(len(actions))

    def run(action: Callable[[], Answer]) -> Answer:
        gate.wait()
        return action()

    with ThreadPoolExecutor(len(actions)) as pool:
        return list(pool.map(run, actions))


def make_exchange(
    database: Database, clock: Clock, addresses: Mapping[ServiceName, str] | None = None
) -> Exchange:
    templates = (PurchaseOrder(), Refund(), PaidWork(), UnlockWork(), Listing(), CloseListing())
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

    def __init__(self, app: FastAPI) -> None:
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._socket.getsockname()[1]}"
        config = uvicorn.Config(app, log_config=None, access_log=False, lifespan="off")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, args=([self._socket],))

    def __enter__(self) -> Self:
        self._thread.start()
        while not self._server.started:
            time.sleep(0.005)
        return self

    def __exit__(self, *_: object) -> None:
        self._server.should_exit = True
        self._thread.join()


class RunningServer(Running):
    def __init__(self, exchange: Exchange, *, requests_per_second: int = 10_000) -> None:
        self.provider = OKPKey.generate_key("Ed25519", auto_kid=True)
        keys = KeySet([self.provider])
        self.app = create_app(
            Services(
                exchange=exchange,
                logins=Logins(ISSUER, AUDIENCE, lambda _: keys),
                rate_limit=RateLimit(requests_per_second),
            ),
            largest_request=100_000,
        )
        super().__init__(self.app)


def set_up(exchange: Exchange) -> None:
    catalog.publish(exchange)
    people.add_principal(exchange, "operator", operator=True)
