"""A tiny login provider that speaks just enough standard OAuth."""

import base64
from collections.abc import Callable
import hashlib
import secrets
import time
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import ECKey

ASSERTION = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"


class LoginProvider:
    def __init__(self, url: str, token: Callable[[str], str]) -> None:
        self.url = url
        self.token = token
        self.clients: dict[str, dict[str, Any]] = {}
        self.used: set[str] = set()
        self.tokens_given = 0
        self.router = APIRouter(prefix="/login", include_in_schema=False)
        self.router.get("/.well-known/openid-configuration")(self.describe)
        self.router.post("/clients", status_code=201)(self.register)
        self.router.post("/token")(self.give_token)

    def describe(self) -> dict[str, str]:
        return {
            "issuer": self.url,
            "token_endpoint": f"{self.url}/token",
            "registration_endpoint": f"{self.url}/clients",
        }

    def register(self, wanted: dict[str, Any]) -> dict[str, Any]:
        if "d" in wanted["jwks"]["keys"][0]:
            raise HTTPException(400, "a private key must never be sent")
        client = f"client-{secrets.token_hex(4)}"
        self.clients[client] = wanted
        return wanted | {"client_id": client}

    def give_token(
        self,
        grant_type: Annotated[str, Form()],
        code: Annotated[str, Form()] = "",
        code_verifier: Annotated[str, Form()] = "",
        client_assertion_type: Annotated[str, Form()] = "",
        client_assertion: Annotated[str, Form()] = "",
    ) -> dict[str, Any]:
        if grant_type == "authorization_code":
            return {
                "access_token": self._redeem(code, code_verifier),
                "expires_in": 300,
            }
        if client_assertion_type != ASSERTION:
            raise HTTPException(400, "invalid_client")
        self.tokens_given += 1
        return {
            "access_token": self.token(self._check(client_assertion)),
            "expires_in": 300,
        }

    def _redeem(self, code: str, verifier: str) -> str:
        """Like Keycloak, a wrong verifier also uses up the code."""
        token, _, challenge = code.partition("~")
        hashed = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()
        )
        first = code not in self.used
        self.used.add(code)
        if not first or hashed.rstrip(b"=").decode() != challenge:
            raise HTTPException(400, "invalid_grant")
        return token

    def _check(self, assertion: str) -> str:
        for client, wanted in self.clients.items():
            key = ECKey.import_key(wanted["jwks"]["keys"][0])
            try:
                claims = jwt.decode(assertion, key, algorithms=["ES256"]).claims
            except JoseError:
                continue
            good = (
                claims["iss"] == claims["sub"] == client
                and claims["aud"] == self.url
            )
            if (
                good
                and claims["exp"] > time.time()
                and claims["jti"] not in self.used
            ):
                self.used.add(claims["jti"])
                return client
        raise HTTPException(401, "invalid_client")
