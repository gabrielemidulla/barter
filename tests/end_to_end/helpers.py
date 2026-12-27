"""Two machines with the production setup.

Also people who log in with a browser.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from html import unescape
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import time
from typing import Any
from urllib.parse import quote

import httpx2
import yaml

from tests.server import helpers as server_helpers
from transactor.connector import agent as connector_agent
from transactor.connector import joining
from transactor.connector.agent import Agent
from transactor.connector.agent_folder import AgentFolder
from transactor.protocol import changes
from transactor.protocol.api import Label
from transactor.protocol.changes import Change

ROOT = Path(__file__).parents[2]
DEVELOPMENT = ROOT / "infrastructure" / "development"
PRODUCTION = ROOT / "infrastructure" / "production"
HERE = Path(__file__).parent
URL = "https://localhost:18443"
_LINK = re.compile(re.escape(URL) + r"/confirm\?change=\S+")


def run(*command: str, folder: Path = ROOT, **environment: str) -> str:
    done = subprocess.run(  # noqa: S603
        command,
        cwd=folder,
        env=os.environ | environment,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, (
        f"{command}\n{done.stdout[-4000:]}\n{done.stderr[-4000:]}"
    )
    return done.stdout


def wait_until(
    what: str, done: Callable[[], object], seconds: float = 120
) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            if done():
                return
            problem = "not yet"
        except (AssertionError, httpx2.HTTPError, ValueError) as error:
            problem = str(error)
        assert time.monotonic() < deadline, f"{what}: {problem}"
        time.sleep(1)


@dataclass
class Machine:
    """One of the two computers. `folder` has the files for production."""

    name: str
    folder: Path
    port: int
    settings: dict[str, str] = field(default_factory=dict[str, str])

    def configure(self, **settings: str) -> None:
        self.settings |= settings
        lines = [f"{name}={value}" for name, value in self.settings.items()]
        (self.folder / ".env").write_text("\n".join(lines))

    def compose(self, *arguments: str) -> str:
        return run("docker", "compose", *arguments, folder=self.folder)

    def operate(self, *arguments: str) -> str:
        """What an operator types: `docker compose run --rm operator ...`."""
        return self.compose("run", "--rm", "-T", "operator", *arguments)

    def sql(self, query: str) -> str:
        command = (
            "gosu",
            "postgres",
            "psql",
            "-At",
            "-d",
            "transactor",
            "-c",
            query,
        )
        return self.compose("exec", "-T", "postgres", *command).strip()

    def traces(self, query: str) -> int:
        """How many traces are stored that match."""
        address = f"http://tempo:3200/api/search?q={quote(query)}"
        answer = self.compose("exec", "-T", "grafana", "wget", "-qO-", address)
        return len(json.loads(answer).get("traces", []))

    def firing(self) -> set[str]:
        """Which alerts Prometheus raises right now."""
        address = "http://localhost:9090/api/v1/alerts"
        answer = self.compose(
            "exec", "-T", "prometheus", "wget", "-qO-", address
        )
        found = json.loads(answer)["data"]["alerts"]
        return {
            each["labels"]["alertname"]
            for each in found
            if each["state"] == "firing"
        }

    def number(self, name: str) -> float | None:
        address = f"http://localhost:9090/api/v1/query?query=min({name})"
        answer = self.compose(
            "exec", "-T", "prometheus", "wget", "-qO-", address
        )
        found = json.loads(answer)["data"]["result"]
        return float(found[0]["value"][1]) if found else None

    def trust(self) -> ssl.SSLContext:
        """Trusts the certificate of this machine's Caddy for `localhost`."""
        file = self.folder / "root.crt"
        path = "/data/caddy/pki/authorities/local/root.crt"
        self.compose("cp", f"caddy:{path}", str(file))
        return ssl.create_default_context(cafile=file)


class _Browser(httpx2.HTTPTransport):
    """Like a browser, it sends secure cookies to `localhost`.

    It does so without HTTPS too.
    """

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        answer = super().handle_request(request)
        answer.headers = httpx2.Headers(
            [
                (
                    name,
                    (
                        re.sub("(?i); *secure", "", value)
                        if name == "set-cookie"
                        else value
                    ),
                )
                for name, value in answer.headers.multi_items()
            ]
        )
        return answer


@dataclass(frozen=True)
class Owner:
    name: str
    trust: ssl.SSLContext

    def confirm(self, link: str) -> None:
        """Opens a link, logs in at the provider, and presses the button."""
        with httpx2.Client(
            transport=_Browser(verify=self.trust), timeout=60
        ) as browser:
            page = browser.get(link, follow_redirects=True)
            [form] = re.findall(r'<form[^>]*action="([^"]+)"', page.text)
            login = {"username": self.name, "password": "dev"}
            page = browser.post(
                unescape(form), data=login, follow_redirects=True
            )
            found = server_helpers.tickets(page)
            assert found, re.findall(r"<p[^>]*>(.*?)</p>", page.text, re.DOTALL)
            for ticket in found:
                done = browser.post(f"{URL}/confirm", data={"ticket": ticket})
                assert done.is_success, done.text

    def change(self, change: Change) -> None:
        self.confirm(changes.confirm_link(URL, change))

    def join(self, folder: Path, name: str) -> None:
        def say(text: str) -> None:
            [link] = _LINK.findall(text)
            self.confirm(link)

        with httpx2.Client(verify=self.trust, timeout=60) as http:
            joining.join(
                AgentFolder(folder),
                http,
                URL,
                Label(name),
                listed=True,
                say=say,
            )


def open_connector(folder: Path, trust: ssl.SSLContext) -> Agent:
    return connector_agent.open_agent(
        AgentFolder(folder), httpx2.Client(verify=trust, timeout=60)
    )


def make_machines(folder: Path) -> tuple[Machine, Machine]:
    first, second = (
        Machine(name, folder / name, port)
        for name, port in (("one", 15432), ("two", 15433))
    )
    shutil.copytree(
        PRODUCTION,
        first.folder,
        ignore=shutil.ignore_patterns("secrets", ".env", "exchange.yaml"),
    )
    run(
        str(first.folder / "create-secrets.sh"),
        TRANSACTOR_IMAGE="transactor:rehearsal",
    )
    secrets = first.folder / "secrets"
    backups = (secrets / "pgbackrest").read_text()
    backups = re.sub(r"(?m)^repo1-(type|s3|path).*\n", "", backups)
    (secrets / "pgbackrest").chmod(0o644)
    (secrets / "pgbackrest").write_text(
        backups.replace(
            "[global]\n", "[global]\nrepo1-type=posix\nrepo1-path=/backups\n"
        )
    )
    for service in ("payments", "fulfilment"):
        (secrets / "services" / service).write_text("a-token")
    (first.folder / "exchange.yaml").write_text(_exchange_settings())
    shutil.copy(HERE / "machine.yaml", first.folder / "compose.override.yaml")
    shutil.copytree(first.folder, second.folder)

    entries = folder / "recovery-list"
    entries.mkdir()
    entries.chmod(0o777)  # The container's user is not ours.
    for machine in (first, second):
        machine.configure(
            COMPOSE_PROJECT_NAME=f"transactor-e2e-{machine.name}",
            MACHINE=machine.name,
            TRANSACTOR_IMAGE="transactor:rehearsal",
            POSTGRES_IMAGE="transactor-postgres:rehearsal",
            DOMAIN="localhost",
            PUBLIC_URL=URL,
            HTTP_PORT="127.0.0.1:18080",
            HTTPS_PORT="127.0.0.1:18443",
            RECOVERY_LIST=str(entries),
            PRIVATE_ADDRESS="127.0.0.1",
            DATABASE_PORT=str(machine.port),
            GRAFANA_PORT=str(machine.port + 10_000),
        )
    return first, second


def _exchange_settings() -> str:
    """The example that we ship, with the addresses of this test."""
    settings: dict[str, Any] = yaml.safe_load(
        (PRODUCTION / "exchange.example.yaml").read_text()
    )
    inside, outside = "http://auth:8080/", "http://localhost:18765/"
    for name, base in (
        ("login_issuer", outside),
        ("login_page_url", outside),
        ("login_keys_url", inside),
        ("login_token_url", inside),
    ):
        settings[name] = re.sub("^https://[^/]+/", base, settings[name])
    for name, service in settings["services"].items():
        service["address"] = f"http://services:8001/{name}"
    return yaml.safe_dump(settings)


def start_helpers(folder: Path) -> None:
    realm: dict[str, Any] = json.loads((DEVELOPMENT / "realm.json").read_text())
    realm["clients"][0]["redirectUris"] = [f"{URL}/confirm/login"]
    (folder / "realm.json").write_text(json.dumps(realm))
    helpers(folder, "up", "--detach")


def helpers(folder: Path, *arguments: str) -> None:
    run(
        "docker",
        "compose",
        "-f",
        str(HERE / "helpers.yaml"),
        *arguments,
        FOLDER=str(folder),
    )
