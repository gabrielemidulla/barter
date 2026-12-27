"""Checks access tokens.

The login provider creates them; the exchange never sees a password.
"""

import base64
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
import hashlib
import math
import secrets
from threading import BoundedSemaphore, Lock
import time
from typing import Any
from urllib.parse import urlencode

import httpx2
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet

_ALGORITHMS = ["RS256", "PS256", "ES256", "EdDSA", "Ed25519"]
_LEEWAY = 30
_FRESH = timedelta(minutes=5)
_KEEP_KEYS = 3600
_ASK_AGAIN = 30
_AFTER_FAILURE = 2
# Anyone can cause these calls, so they must not keep every thread busy.
_WASTE_AT_ONCE = 4


class LoginError(Exception):
    """The access token is missing, expired or not meant for this exchange."""


class ProviderError(Exception):
    """The login provider does not answer, so nobody can be checked."""


@dataclass(frozen=True, slots=True)
class Login:
    """Who an accepted access token stands for.

    Attributes:
        subject: The login provider's ID for the person or program.
        fresh: The person entered their login in the last few minutes.
            Sensitive changes need this.
    """

    subject: str
    fresh: bool


class Logins:
    """Checks the access tokens that one login provider creates."""

    def __init__(
        self, issuer: str, audience: str, keys: Callable[[bool], KeySet]
    ) -> None:
        self._keys = keys
        self._claims = jwt.JWTClaimsRegistry(
            leeway=_LEEWAY,
            iss={"essential": True, "value": issuer},
            aud={"essential": True, "value": audience},
            sub={"essential": True},
            exp={"essential": True},
        )

    def check(self, token: str) -> Login:
        """Check the token's signature, issuer, audience and expiry.

        Raises:
            LoginError: The token is not valid, or names nobody.
            ProviderError: The provider's keys cannot be read.
        """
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
            return jwt.decode(
                token, self._keys(False), algorithms=_ALGORITHMS
            ).claims
        except (JoseError, ValueError):
            # The provider may have started using a new key.
            return jwt.decode(
                token, self._keys(True), algorithms=_ALGORITHMS
            ).claims


class PublishedKeys:
    """The login provider's public keys, from its website.

    They are kept for an hour.
    """

    def __init__(self, url: str) -> None:
        self._url = url
        self._lock = Lock()
        self._found: KeySet | None = None
        self._asked_at = -math.inf

    def __call__(self, again: bool) -> KeySet:
        """Return the keys, asking the website if they may be too old.

        Only one thread asks at a time. The others go on with the old keys.

        Args:
            again: Ask again soon, not only after an hour. For a token that the
                keys we have do not fit.

        Raises:
            ProviderError: There are no keys yet and the provider does not
                answer.
        """
        found = self._found
        age = time.monotonic() - self._asked_at
        if found is not None and age <= (_ASK_AGAIN if again else _KEEP_KEYS):
            return found
        # Only one request asks. The others go on with the keys we have, if any.
        if not self._lock.acquire(blocking=found is None):
            assert found is not None  # noqa: S101
            return found
        try:
            if (
                self._found is None
                and time.monotonic() - self._asked_at < _AFTER_FAILURE
            ):
                raise ProviderError(
                    "the login provider did not answer a moment ago"
                )
            if self._found is found:
                self._asked_at = time.monotonic()
                self._found = self._ask()
        except (httpx2.HTTPError, JoseError, ValueError) as error:
            if found is None:
                raise ProviderError(
                    "the login provider does not answer"
                ) from error
        finally:
            self._lock.release()
        assert self._found is not None  # noqa: S101
        return self._found

    def _ask(self) -> KeySet:
        return KeySet.import_key_set(
            httpx2.get(self._url, timeout=5).raise_for_status().json()
        )


@dataclass(frozen=True, slots=True)
class LoginPage:
    """Sends an owner's browser to the login provider, and learns who came back.

    The access token goes straight from the provider to the exchange. The
    owner's own machine never holds it, so an agent running there cannot use it.
    """

    address: str
    token_url: str
    client: str
    public_url: str
    secret: str | None = field(default=None, repr=False)
    _wasting: BoundedSemaphore = field(
        default_factory=lambda: BoundedSemaphore(_WASTE_AT_ONCE), repr=False
    )

    @property
    def return_to(self) -> str:
        """Where the provider sends the browser back to."""
        return f"{self.public_url.rstrip('/')}/confirm/login"

    def link(self, state: str, verifier: str) -> str:
        """The provider's address that starts one login, with PKCE.

        Args:
            state: Comes back unchanged with the answer.
            verifier: A secret that `finish` needs for the same login.
        """
        challenge = hashlib.sha256(verifier.encode()).digest()
        return f"{self.address}?" + urlencode(
            {
                "response_type": "code",
                "client_id": self.client,
                "redirect_uri": self.return_to,
                "scope": "openid",
                "state": state,
                "code_challenge": (
                    base64.urlsafe_b64encode(challenge).rstrip(b"=").decode()
                ),
                "code_challenge_method": "S256",
                # Ask for the password even if the browser is already logged in.
                "prompt": "login",
                "max_age": "0",
            }
        )

    def waste(self, code: str) -> None:
        """Make a code useless.

        It works once, and the provider sees that the verifier is wrong.
        """
        if code and self._wasting.acquire(blocking=False):
            try:
                self.finish(code, secrets.token_urlsafe(48))
            except (LoginError, ProviderError):
                pass
            finally:
                self._wasting.release()

    def finish(self, code: str, verifier: str) -> str:
        """Trade the code for the access token of whoever logged in.

        Raises:
            LoginError: The provider refused the code.
            ProviderError: The provider does not answer, or sends no token.
        """
        form = {
            "grant_type": "authorization_code",
            "client_id": self.client,
            "redirect_uri": self.return_to,
            "code": code,
            "code_verifier": verifier,
        }
        if self.secret is not None:
            form["client_secret"] = self.secret
        try:
            answer = httpx2.post(self.token_url, data=form, timeout=5)
            if answer.is_client_error:
                raise LoginError("the login provider refused the code")
            token = answer.raise_for_status().json()["access_token"]
        except (httpx2.HTTPError, ValueError, KeyError, TypeError) as error:
            raise ProviderError("the login provider does not answer") from error
        if not isinstance(token, str):
            raise ProviderError("the login provider sent no token")
        return token
