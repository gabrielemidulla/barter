"""Logs the agent in with its own key.

This is the standard OAuth client credentials flow.
"""

import base64
from dataclasses import dataclass
from ipaddress import ip_address
import json
from threading import Lock
import time
from typing import Any
from urllib.parse import urlsplit
import uuid

import httpx2
from joserfc import jwt
from joserfc.jwk import ECKey
from pydantic import BaseModel, ValidationError

from barter.connector.errors import ConnectorError, UnreachableError

_ASSERTION = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
_RENEW_BEFORE = 30


class _Provider(BaseModel):
    """What we need of the provider's metadata (RFC 8414)."""

    issuer: str
    token_endpoint: str
    registration_endpoint: str | None = None


class _Subject(BaseModel):
    sub: str


class _Registered(BaseModel):
    client_id: str


class _Given(BaseModel):
    access_token: str
    expires_in: float = 60


@dataclass(frozen=True, slots=True)
class _Kept:
    token: str
    until: float


def check_address(url: str) -> str:
    """Only HTTPS, except on this machine.

    Otherwise anyone on the way could read along.
    """
    try:
        parts = urlsplit(url)
        _ = parts.port  # Only checked once someone reads it.
    except ValueError as error:
        raise ConnectorError(f"This is not a usable address: {url}") from error
    if (
        parts.hostname is None
        or parts.username is not None
        or parts.query
        or parts.fragment
    ):
        raise ConnectorError(f"This is not a usable address: {url}")
    if parts.scheme != "https" and not (
        parts.scheme == "http" and _is_here(parts.hostname)
    ):
        raise ConnectorError(f"This address must start with https: {url}")
    return url.rstrip("/")


def _is_here(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


class Login:
    """Keeps an access token in memory and renews it in time.

    Safe to share between threads.
    """

    def __init__(
        self, http: httpx2.Client, issuer: str, client: str, key: ECKey
    ) -> None:
        self._http = http
        self._issuer = issuer
        self._client = client
        self._key = key
        self._lock = Lock()
        self._kept: _Kept | None = None
        self._endpoint: str | None = None

    def token(self, *, not_this: str | None = None) -> str:
        """`not_this` is a token that the exchange has just refused."""
        with self._lock:
            kept = self._kept
            if (
                kept is None
                or kept.until <= time.monotonic()
                or kept.token == not_this
            ):
                kept = self._kept = self._ask()
            return kept.token

    def subject(self) -> str:
        """What the exchange calls this login.

        The agent's key claims name it.
        """
        try:
            body = self.token().split(".")[1]
            claims = json.loads(
                base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
            )
            return _Subject.model_validate(claims).sub
        except (IndexError, ValueError) as error:
            raise ConnectorError(
                "The login provider's token does not name this agent."
            ) from error

    def _ask(self) -> _Kept:
        if self._endpoint is None:
            self._endpoint = _find_provider(
                self._http, self._issuer
            ).token_endpoint
        now = int(time.time())
        claims = {
            "iss": self._client,
            "sub": self._client,
            "aud": self._issuer,
            "jti": uuid.uuid4().hex,
            "iat": now,
            "exp": now + 60,
        }
        header = {"alg": "ES256", "kid": self._key.thumbprint()}
        asked = time.monotonic()
        answer = _send(
            self._http,
            "POST",
            self._endpoint,
            data={
                "grant_type": "client_credentials",
                "client_id": self._client,
                "client_assertion_type": _ASSERTION,
                "client_assertion": jwt.encode(
                    header, claims, self._key, algorithms=["ES256"]
                ),
            },
        )
        if answer.is_client_error:
            raise ConnectorError(
                "The login provider does not accept this agent's login key."
            )
        given = _read(answer, _Given)
        return _Kept(
            given.access_token, asked + max(given.expires_in - _RENEW_BEFORE, 1)
        )


def public_login_key(key: ECKey) -> dict[str, Any]:
    """What the login provider has to know. It contains nothing secret."""
    public = key.as_dict(private=False)
    return {
        "keys": [
            public | {"kid": key.thumbprint(), "use": "sig", "alg": "ES256"}
        ]
    }


def register(
    http: httpx2.Client,
    issuer: str,
    name: str,
    key: ECKey,
    permission: str | None = None,
) -> str:
    """Tells the login provider about this agent (RFC 7591).

    Returns:
        The client ID that the provider gives out.

    Raises:
        ConnectorError: The provider has no automatic registration, or refuses.
        UnreachableError: The provider cannot be reached or understood.
    """
    endpoint = _find_provider(http, issuer).registration_endpoint
    by_hand = (
        "Ask whoever runs it to register this agent, then use --login-client."
    )
    if endpoint is None:
        raise ConnectorError(
            f"The login provider has no automatic registration. {by_hand}"
        )
    answer = _send(
        http,
        "POST",
        check_address(endpoint),
        json={
            "client_name": name,
            "grant_types": ["client_credentials"],
            "response_types": [],
            "redirect_uris": [],
            "token_endpoint_auth_method": "private_key_jwt",
            "token_endpoint_auth_signing_alg": "ES256",
            "jwks": public_login_key(key),
        },
        headers=(
            {}
            if permission is None
            else {"Authorization": f"Bearer {permission}"}
        ),
    )
    if answer.is_client_error:
        raise ConnectorError(
            f"The login provider refused to register this agent. {by_hand}"
        )
    return _read(answer, _Registered).client_id


def _find_provider(http: httpx2.Client, issuer: str) -> _Provider:
    check_address(issuer)
    url = f"{issuer.rstrip('/')}/.well-known/openid-configuration"
    found = _read(_send(http, "GET", url), _Provider)
    if found.issuer != issuer:
        raise ConnectorError("The login provider says it is a different one.")
    check_address(found.token_endpoint)
    return found


def _send(
    http: httpx2.Client, method: str, url: str, **more: Any
) -> httpx2.Response:
    try:
        answer = http.request(method, url, **more)
    except httpx2.HTTPError as error:
        raise UnreachableError(
            "The login provider cannot be reached. Try again later."
        ) from error
    if answer.status_code in {408, 429}:
        raise UnreachableError("The login provider is busy. Try again later.")
    return answer


def _read[T: BaseModel](answer: httpx2.Response, kind: type[T]) -> T:
    try:
        return kind.model_validate_json(answer.raise_for_status().content)
    except (httpx2.HTTPStatusError, ValidationError) as error:
        raise UnreachableError(
            "The login provider gave an unusable answer."
        ) from error
