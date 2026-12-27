"""Access tokens, and requests that are too large, too many or nonsense."""

import base64
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, wait
import hmac
import json
import threading
import time

import httpx2
from joserfc import jwt
from joserfc.jwk import KeySet, OKPKey, RSAKey
import pytest

from tests.server import helpers
from tests.server.helpers import AUDIENCE, ISSUER, Trader, World
from transactor.server.api.rate_limit import RateLimit
from transactor.server.logins import (
    LoginError,
    LoginPage,
    Logins,
    ProviderError,
    PublishedKeys,
)


@pytest.mark.parametrize(
    "changes",
    [
        {"iss": "https://elsewhere.test"},
        {"aud": "another-app"},
        {"exp": 1},
        {"exp": None},
        {"sub": None},
        {"sub": ""},
        {"sub": 5},
        {"nbf": int(time.time()) + 3600},
    ],
)
def test_a_token_for_someone_else_is_refused(
    world: World, atlas: Trader, changes: dict[str, object]
) -> None:
    token = world.token(atlas.login, **changes)
    answer = world.http.get(
        "/transactions", headers={"Authorization": f"Bearer {token}"}
    )
    assert helpers.problem(answer) == "login-needed"
    assert answer.headers["WWW-Authenticate"] == "Bearer"


def test_forged_tokens_are_refused(world: World, atlas: Trader) -> None:
    good = world.token(atlas.login)
    head, body, signature = good.split(".")
    stranger = OKPKey.generate_key("Ed25519")
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": atlas.login,
        "exp": int(time.time()) + 60,
    }
    forged = jwt.encode(
        {"alg": "Ed25519", "kid": world.provider.kid},
        claims,
        stranger,
        algorithms=["Ed25519"],
    )
    unsigned = "eyJhbGciOiJub25lIn0." + body + "."
    for token in (
        "x",
        "a.b.c",
        f"{head}.{body}.{signature[::-1]}",
        forged,
        unsigned,
    ):
        answer = world.http.get(
            "/transactions", headers={"Authorization": f"Bearer {token}"}
        )
        assert helpers.problem(answer) == "login-needed"
    assert helpers.problem(world.http.get("/transactions")) == "login-needed"


def test_a_login_nobody_registered(world: World) -> None:
    headers = {"Authorization": f"Bearer {world.token('stranger')}"}
    assert (
        helpers.problem(world.http.get("/templates", headers=headers))
        == "not-registered"
    )


def test_keys_are_read_again_when_the_provider_changes_them() -> None:
    old, new = (RSAKey.generate_key(2048, auto_kid=True) for _ in range(2))
    published = [old]

    def keys(again: bool) -> KeySet:
        return KeySet([published[-1] if again else old])

    logins = Logins(ISSUER, AUDIENCE, keys)
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "me",
        "exp": int(time.time()) + 60,
    }
    token = jwt.encode({"alg": "RS256", "kid": new.kid}, claims, new)
    with pytest.raises(LoginError):
        logins.check(token)
    published.append(new)
    assert logins.check(token).subject == "me"


def test_a_public_key_cannot_be_used_as_a_password() -> None:
    """The classic trick: sign with HMAC.

    The provider's public key is used as the secret.
    """
    provider = RSAKey.generate_key(2048, auto_kid=True)
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "me",
        "exp": int(time.time()) + 60,
    }
    signed = ".".join(
        _encode(json.dumps(part).encode())
        for part in ({"alg": "HS256"}, claims)
    )
    mac = hmac.digest(provider.as_pem(private=False), signed.encode(), "sha256")
    token = f"{signed}.{_encode(mac)}"
    logins = Logins(ISSUER, AUDIENCE, lambda _: KeySet([provider]))
    with pytest.raises(LoginError):
        logins.check(token)


def test_a_slow_or_missing_provider_does_not_stop_known_logins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = RSAKey.generate_key(2048, auto_kid=True)
    keys = {"keys": [provider.as_dict(private=False)]}
    asked, answer_now = threading.Event(), threading.Event()

    def missing(*_: object, **__: object) -> httpx2.Response:
        raise httpx2.ConnectError("nobody there")

    def quick(url: str, **_: object) -> httpx2.Response:
        return httpx2.Response(
            200, json=keys, request=httpx2.Request("GET", url)
        )

    def slow(*_: object, **__: object) -> httpx2.Response:
        asked.set()
        answer_now.wait(10)
        raise httpx2.ReadTimeout("too slow")

    published = PublishedKeys("https://login.test/keys")
    logins = Logins(ISSUER, AUDIENCE, published)
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "me",
        "exp": int(time.time()) + 60,
    }
    token = jwt.encode({"alg": "RS256", "kid": provider.kid}, claims, provider)
    monkeypatch.setattr(httpx2, "get", missing)
    with pytest.raises(ProviderError):
        logins.check(token)
    monkeypatch.setattr("transactor.server.logins._AFTER_FAILURE", 0)
    monkeypatch.setattr(httpx2, "get", quick)
    assert logins.check(token).subject == "me"

    monkeypatch.setattr("transactor.server.logins._ASK_AGAIN", 0)
    monkeypatch.setattr(httpx2, "get", slow)
    with ThreadPoolExecutor(1) as pool:
        garbage = pool.submit(published, True)
        assert asked.wait(5)
        started = time.monotonic()
        assert logins.check(token).subject == "me"
        assert time.monotonic() - started < 1
        answer_now.set()
        assert garbage.result()


def test_large_requests_stop_early(world: World, atlas: Trader) -> None:
    assert atlas.draft("listing", {"item": "x" * 200_000}).status_code == 413

    def endless() -> Iterator[bytes]:
        while True:
            yield b"x" * 65536

    try:
        streamed = world.http.post("/transactions", content=endless())
        assert streamed.status_code == 413
    except httpx2.TransportError:
        pass  # The server hung up while we were still sending.
    helpers.ok(atlas.send("GET", "/transactions"))


def test_strangers_cannot_keep_the_page_for_logins_busy() -> None:
    """Each made-up code is asked about at the login provider.

    This can be slow.
    """
    asked: list[str] = []
    gate = threading.Event()
    page = LoginPage(
        address="https://login.test",
        token_url="https://login.test/token",  # noqa: S106
        client="x",
        public_url="https://exchange.test",
    )

    def slow(url: str, **_: object) -> httpx2.Response:
        asked.append(url)
        gate.wait(10)
        return httpx2.Response(400)

    with pytest.MonkeyPatch.context() as patch, ThreadPoolExecutor(20) as pool:
        patch.setattr(httpx2, "post", slow)
        waiting = [pool.submit(page.waste, "code") for _ in range(20)]
        done, _ = wait(waiting, timeout=1)
        gate.set()
    assert (len(done), len(asked)) == (16, 4)


def test_requests_per_login_are_limited() -> None:
    limit = RateLimit(2)
    assert [limit.allows("a") for _ in range(11)] == [True] * 10 + [False]
    assert limit.allows("b")


def test_nonsense_gets_a_clear_answer(world: World, atlas: Trader) -> None:
    headers = {"Authorization": f"Bearer {world.token(atlas.login)}"}
    for body in (
        b"",
        b"{",
        b"[]",
        b"null",
        b'"x"',
        b"\xff",
        b'{"a":NaN}',
        b"[" * 50_000,
    ):
        answer = world.http.post(
            "/transactions",
            content=body,
            headers=headers | {"Content-Type": "application/json"},
        )
        assert helpers.problem(answer) == "invalid"
    assert (
        helpers.problem(atlas.send("GET", "/transactions/not-an-id"))
        == "invalid"
    )
    assert helpers.problem(atlas.send("GET", "/nowhere")) == "not-found"


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()
