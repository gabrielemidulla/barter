"""The settings of the exchange.

They come from a YAML file. BARTER_SETTINGS_FILE says where it is. An
environment variable, such as BARTER_OPERATOR, wins over the file. Secrets
are in files of their own.
"""

from datetime import timedelta
import os
from pathlib import Path
from typing import Self, override

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

from barter.core.calls import Service
from barter.protocol.ids import ExchangeId, PrincipalId, ServiceName
from barter.protocol.keys import PrivateKey
from barter.server.exchange import Exchange
from barter.server.storage.database import Database
from barter.server.storage.recovery_list import RecoveryList
from barter.server.template_library import Library
from barter.server.worker.adapters import Adapter, HttpAdapter

_SECRETS = Path("/run/secrets")
_SETTINGS_FILE = "BARTER_SETTINGS_FILE"


class DatabaseSettings(BaseSettings):
    """How to reach the database.

    Attributes:
        needs_second_copy: Always true in production: nothing is sent outside
            unless Postgres waits for a copy.
    """

    model_config = SettingsConfigDict(
        env_prefix="BARTER_",
        extra="ignore",
        # Or a mistake in one setting would print the others, and with them the
        # passwords.
        hide_input_in_errors=True,
    )

    database_url: SecretStr = Field(
        description="Such as postgresql+psycopg://user@host/name"
    )
    database_password_file: Path | None = None
    database_connections: int = Field(default=20, ge=2)
    needs_second_copy: bool = False

    @classmethod
    @override
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """The first one that has a setting wins."""
        sources = (init_settings, env_settings, file_secret_settings)
        name = os.environ.get(_SETTINGS_FILE)
        return (
            sources if name is None else (*sources, _read(settings_cls, name))
        )

    @classmethod
    def load(cls) -> Self:
        """Read the settings file, the environment, and /run/secrets.

        Raises:
            ValueError: A setting is missing or wrong.
        """
        folder = _SECRETS if _SECRETS.is_dir() else None
        try:
            return cls(_secrets_dir=folder)  # pyright: ignore[reportCallIssue]
        except ValidationError as error:
            wrong = "".join(
                f"\n  {'.'.join(map(str, each['loc']))}: {each['msg']}"
                for each in error.errors(include_input=False)
            )
            raise ValueError(
                f"the file in {_SETTINGS_FILE} or an environment variable,"
                f" such as BARTER_DATABASE_URL, has to set:{wrong}"
            ) from None

    def database(self) -> Database:
        """A new connection pool with these settings."""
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
    """The migration logs in as the owner of the tables.

    Attributes:
        api_account: The database account of the API and the worker. It cannot
            change log entries.
    """

    api_account: str | None = Field(
        default=None, pattern=r"^[a-z_][a-z0-9_]{0,62}$"
    )


class ServiceSettings(BaseModel):
    """An outside service that a deal may call. Nothing else can be reached."""

    model_config = ConfigDict(
        extra="forbid", frozen=True, hide_input_in_errors=True
    )

    address: str = Field(pattern=r"^https?://[^\s?#]+$")
    token_file: Path | None = None
    # No defaults, because a wrong guess could charge someone twice.
    can_look_up: bool
    recognises_repeats: bool
    longest_call_seconds: int = Field(default=30, ge=1, le=600)


class Settings(DatabaseSettings):
    """What both the API and the worker need.

    Attributes:
        templates: Which installed templates to offer, by the name of their
            Python entry point.
        erase_after_days: How long deals with personal data stay after their
            last possible refund.
        keep_messages_days: Messages between agents are deleted after this
            time, with their files.
        recovery_list: A folder that is not on the database's disk, for every
            revocation and erasure.
        telemetry_url: An OpenTelemetry collector, such as
            http://collector:4318.
    """

    exchange_id: ExchangeId
    operator: PrincipalId
    receipt_key_file: Path
    templates: tuple[str, ...] = ()
    erase_after_days: int | None = Field(default=30, ge=0)
    keep_messages_days: int = Field(default=30, ge=1)
    recovery_list: Path | None = None
    telemetry_url: str | None = Field(
        default=None, pattern=r"^https?://[^\s?#]+$"
    )
    services: dict[ServiceName, ServiceSettings] = Field(
        default_factory=dict[ServiceName, ServiceSettings]
    )

    def exchange(self) -> Exchange:
        """Build the exchange.

        Reads its key, loads templates and opens the database.
        """
        return Exchange(
            id=self.exchange_id,
            operator=self.operator,
            key=PrivateKey.from_json(self.receipt_key_file.read_text()),
            database=self.database(),
            erase_after=(
                None
                if self.erase_after_days is None
                else timedelta(days=self.erase_after_days)
            ),
            keep_messages=timedelta(days=self.keep_messages_days),
            library=Library.from_plugins(
                self.templates,
                {
                    name: service.address
                    for name, service in self.services.items()
                },
            ),
        )

    def lost_entries(self) -> RecoveryList | None:
        """The recovery list, or None if no folder is set."""
        return (
            None
            if self.recovery_list is None
            else RecoveryList(self.recovery_list)
        )


class ServerSettings(Settings):
    """The settings of the API.

    Attributes:
        login_page_url: Where the browser of an owner goes to log in.
        login_client: What the login provider calls the exchange itself.
        public_url: Where people and agents reach this exchange.
    """

    login_issuer: str
    login_audience: str
    login_keys_url: str
    login_page_url: str
    login_token_url: str
    login_client: str = "barter"
    login_client_secret_file: Path | None = None
    public_url: str = Field(pattern=r"^https?://[^\s?#]+$")
    requests_per_second: int = Field(default=20, ge=1)
    largest_request: int = Field(default=1_000_000, ge=1000)


class WorkerSettings(Settings):
    """The settings of the worker.

    Attributes:
        worker_threads: How many deals one worker process can move forward at
            the same time.
    """

    worker_threads: int = Field(default=8, ge=1, le=100)

    @override
    def database(self) -> Database:
        """A connection pool large enough for this worker.

        Every thread needs a connection, and so do the listener and the cleaner.
        """
        needed = max(self.database_connections, self.worker_threads + 4)
        return self.model_copy(  # noqa: SLF001, a copy of this object
            update={"database_connections": needed}
        )._connect()

    def adapters(self) -> dict[ServiceName, Adapter]:
        """One adapter for each configured service."""
        return {
            name: HttpAdapter(
                service.address,
                Service(
                    can_look_up=service.can_look_up,
                    recognises_repeats=service.recognises_repeats,
                    longest_call=timedelta(
                        seconds=service.longest_call_seconds
                    ),
                ),
                (
                    None
                    if service.token_file is None
                    else service.token_file.read_text().strip()
                ),
            )
            for name, service in self.services.items()
        }


def _read(settings: type[BaseSettings], name: str) -> YamlConfigSettingsSource:
    """The settings in this file.

    Raises:
        ValueError: The file does not exist, or has a field that nothing reads.
    """
    if not Path(name).is_file():
        raise ValueError(f"there is no settings file at {name}")
    source = YamlConfigSettingsSource(settings, yaml_file=name)
    known = {
        field
        for kind in (MigrationSettings, ServerSettings, WorkerSettings)
        for field in kind.model_fields
    }
    if unknown := source.yaml_data.keys() - known:
        raise ValueError(f"{name} has unknown settings: {sorted(unknown)}")
    return source
