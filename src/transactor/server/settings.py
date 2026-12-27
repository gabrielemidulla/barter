"""Settings, read from environment variables. Secrets are read from files."""

from datetime import timedelta
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from transactor.core.effects import Service
from transactor.protocol.ids import ExchangeId, PrincipalId, ServiceName
from transactor.protocol.keys import PrivateKey
from transactor.server.exchange import Exchange
from transactor.server.library import Library
from transactor.server.storage.database import Database
from transactor.server.storage.recovery_list import RecoveryList
from transactor.server.worker.adapters import Adapter, HttpAdapter

_SECRETS = Path("/run/secrets")


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TRANSACTOR_",
        extra="ignore",
        # Or a mistake in one setting would print the others, and with them the passwords.
        hide_input_in_errors=True,
    )

    database_url: SecretStr = Field(description="Such as postgresql+psycopg://user@host/name")
    database_password_file: Path | None = None
    database_connections: int = Field(default=20, ge=2)
    needs_second_copy: bool = False
    """Always true in production: nothing is sent outside unless Postgres waits for a copy."""

    @classmethod
    def load(cls) -> Self:
        folder = _SECRETS if _SECRETS.is_dir() else None
        return cls(_secrets_dir=folder)  # pyright: ignore[reportCallIssue]

    def database(self) -> Database:
        return self._connect()

    def _connect(self) -> Database:
        file = self.database_password_file
        password = None if file is None else file.read_text().strip()
        return Database(
            self.database_url.get_secret_value(),
            password,
            connections=self.database_connections,
            needs_copy=self.needs_second_copy,
        )


class MigrationSettings(DatabaseSettings):
    """The migration logs in as the owner of the tables."""

    api_account: str | None = Field(default=None, pattern=r"^[a-z_][a-z0-9_]{0,62}$")
    """The database account of the API and the worker. It cannot change log entries."""


class ServiceSettings(BaseModel):
    """An outside service that effects may call. Nothing else can be reached."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    address: str = Field(pattern=r"^https?://[^\s?#]+$")
    token_file: Path | None = None
    # No defaults, because a wrong guess could charge someone twice.
    can_look_up: bool
    recognises_repeats: bool
    longest_call_seconds: int = Field(default=30, ge=1, le=600)


class Settings(DatabaseSettings):
    exchange_id: ExchangeId
    operator: PrincipalId
    receipt_key_file: Path
    templates: tuple[str, ...] = ()
    """Which installed templates to offer, by the name of their Python entry point."""
    erase_after_days: int | None = Field(default=30, ge=0)
    """How long deals with personal data stay after their last possible refund."""
    keep_messages_days: int = Field(default=30, ge=1)
    """Messages between agents are deleted after this time, with their files."""
    recovery_list: Path | None = None
    """A folder that is not on the database's disk, for every revocation and erasure."""
    telemetry_url: str | None = Field(default=None, pattern=r"^https?://[^\s?#]+$")
    """An OpenTelemetry collector, such as http://collector:4318."""
    services: dict[ServiceName, ServiceSettings] = Field(
        default_factory=dict[ServiceName, ServiceSettings]
    )

    def exchange(self) -> Exchange:
        return Exchange(
            id=self.exchange_id,
            operator=self.operator,
            key=PrivateKey.from_json(self.receipt_key_file.read_text()),
            database=self.database(),
            erase_after=(
                None if self.erase_after_days is None else timedelta(days=self.erase_after_days)
            ),
            keep_messages=timedelta(days=self.keep_messages_days),
            library=Library.from_plugins(
                self.templates, {name: service.address for name, service in self.services.items()}
            ),
        )

    def lost_entries(self) -> RecoveryList | None:
        return None if self.recovery_list is None else RecoveryList(self.recovery_list)


class ServerSettings(Settings):
    login_issuer: str
    login_audience: str
    login_keys_url: str
    login_page_url: str
    """Where the browser of an owner goes to log in."""
    login_token_url: str
    login_client: str = "transactor"
    """What the login provider calls the exchange itself."""
    login_client_secret_file: Path | None = None
    public_url: str = Field(pattern=r"^https?://[^\s?#]+$")
    """Where people and agents reach this exchange."""
    requests_per_second: int = Field(default=20, ge=1)
    largest_request: int = Field(default=1_000_000, ge=1000)


class WorkerSettings(Settings):
    worker_threads: int = Field(default=8, ge=1, le=100)
    """How many deals one worker process can move forward at the same time."""

    def database(self) -> Database:
        """Every thread needs a connection, and so do the listener and the cleaner."""
        needed = max(self.database_connections, self.worker_threads + 4)
        return self.model_copy(update={"database_connections": needed})._connect()

    def adapters(self) -> dict[ServiceName, Adapter]:
        return {
            name: HttpAdapter(
                service.address,
                Service(
                    can_look_up=service.can_look_up,
                    recognises_repeats=service.recognises_repeats,
                    longest_call=timedelta(seconds=service.longest_call_seconds),
                ),
                None if service.token_file is None else service.token_file.read_text().strip(),
            )
            for name, service in self.services.items()
        }
