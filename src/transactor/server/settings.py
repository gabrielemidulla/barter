"""Settings, read from environment variables. Secrets are read from files."""

from pathlib import Path
from typing import Self

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from transactor.protocol.ids import ExchangeId, PrincipalId, ServiceName
from transactor.protocol.keys import PrivateKey
from transactor.server.exchange import Exchange
from transactor.server.library import Library
from transactor.server.storage.database import Database

_SECRETS = Path("/run/secrets")


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TRANSACTOR_", extra="ignore")

    database_url: SecretStr = Field(description="Such as postgresql+psycopg://user@host/name")
    database_password_file: Path | None = None
    database_connections: int = Field(default=20, ge=2)

    @classmethod
    def load(cls) -> Self:
        folder = _SECRETS if _SECRETS.is_dir() else None
        return cls(_secrets_dir=folder)  # pyright: ignore[reportCallIssue]

    def database(self) -> Database:
        file = self.database_password_file
        password = None if file is None else file.read_text().strip()
        return Database(
            self.database_url.get_secret_value(), password, connections=self.database_connections
        )


class MigrationSettings(DatabaseSettings):
    """The migration logs in as the owner of the tables."""

    api_account: str | None = Field(default=None, pattern=r"^[a-z_][a-z0-9_]{0,62}$")
    """The database account of the API and the worker. It cannot change log entries."""


class Settings(DatabaseSettings):
    exchange_id: ExchangeId
    operator: PrincipalId
    receipt_key_file: Path
    service_addresses: dict[ServiceName, str] = Field(default_factory=dict[ServiceName, str])

    def exchange(self) -> Exchange:
        return Exchange(
            id=self.exchange_id,
            operator=self.operator,
            key=PrivateKey.from_json(self.receipt_key_file.read_text()),
            database=self.database(),
            library=Library.from_plugins(self.service_addresses),
        )


class ServerSettings(Settings):
    login_issuer: str
    login_audience: str
    login_keys_url: str
    requests_per_second: int = Field(default=20, ge=1)
    largest_request: int = Field(default=1_000_000, ge=1000)
