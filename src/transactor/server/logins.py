"""Checks access tokens. The login provider creates them; the exchange never sees a password."""

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from threading import Lock
from typing import Any

import httpx
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet

_ALGORITHMS = ["RS256", "PS256", "ES256", "EdDSA", "Ed25519"]
_LEEWAY = 30
_FRESH = timedelta(minutes=5)
_KEEP_KEYS = 3600
_ASK_AGAIN = 30
_AFTER_FAILURE = 2


class LoginError(Exception):
    """The access token is missing, expired or not meant for this exchange."""


class ProviderError(Exception):
    """The login provider does not answer, so nobody can be checked."""


@dataclass(frozen=True, slots=True)
class Login:
    subject: str
    fresh: bool
    """The person entered their login in the last few minutes. Sensitive changes need this."""


class Logins:
    def __init__(self, issuer: str, audience: str, keys: Callable[[bool], KeySet]) -> None:
        self._keys = keys
        self._claims = jwt.JWTClaimsRegistry(
            leeway=_LEEWAY,
            iss={"essential": True, "value": issuer},
            aud={"essential": True, "value": audience},
            sub={"essential": True},
            exp={"essential": True},
        )

    def check(self, token: str) -> Login:
        try:
            claims = self._decode(token)
            self._claims.validate(claims)
        except (JoseError, ValueError, TypeError, KeyError) as error:
            raise LoginError("the access token is not valid") from error
        subject, logged_in = claims["sub"], claims.get("auth_time")
        if not isinstance(subject, str) or not subject:
            raise LoginError("the access token names nobody")
        fresh = (
            isinstance(logged_in, int)
            and -_LEEWAY <= time.time() - logged_in <= _FRESH.total_seconds()
        )
        return Login(subject, fresh)

    def _decode(self, token: str) -> dict[str, Any]:
        try:
            return jwt.decode(token, self._keys(False), algorithms=_ALGORITHMS).claims
        except (JoseError, ValueError):
            # The provider may have started using a new key.
            return jwt.decode(token, self._keys(True), algorithms=_ALGORITHMS).claims


class PublishedKeys:
    """The login provider's public keys, read from its website and kept for an hour."""

    def __init__(self, url: str) -> None:
        self._url = url
        self._lock = Lock()
        self._found: KeySet | None = None
        self._asked_at = -math.inf

    def __call__(self, again: bool) -> KeySet:
        found = self._found
        age = time.monotonic() - self._asked_at
        if found is not None and age <= (_ASK_AGAIN if again else _KEEP_KEYS):
            return found
        # Only one request asks. The others go on with the keys we have, if any.
        if not self._lock.acquire(blocking=found is None):
            assert found is not None  # noqa: S101
            return found
        try:
            if self._found is None and time.monotonic() - self._asked_at < _AFTER_FAILURE:
                raise ProviderError("the login provider did not answer a moment ago")
            if self._found is found:
                self._asked_at = time.monotonic()
                self._found = self._ask()
        except (httpx.HTTPError, JoseError, ValueError) as error:
            if found is None:
                raise ProviderError("the login provider does not answer") from error
        finally:
            self._lock.release()
        assert self._found is not None  # noqa: S101
        return self._found

    def _ask(self) -> KeySet:
        return KeySet.import_key_set(httpx.get(self._url, timeout=5).raise_for_status().json())
