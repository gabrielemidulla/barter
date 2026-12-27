"""Publish and disable templates, and list what is available."""

from pydantic import JsonValue
from sqlalchemy import Connection, insert, select, update

from transactor.protocol.api import AgentInfo, TemplateInfo
from transactor.protocol.ids import TemplateName
from transactor.server.exchange import Exchange
from transactor.server.operations import agreements
from transactor.server.storage import deals, log
from transactor.server.storage.tables import agents, templates


class CatalogError(Exception):
    """The installed templates do not match the published ones."""


def publish(exchange: Exchange) -> list[str]:
    """Record every installed template that is new. A published version never changes."""

    def work(connection: Connection) -> list[str]:
        new: list[str] = []
        now = exchange.clock()
        for installed in exchange.library:
            template = installed.template
            if installed.missing:
                raise CatalogError(
                    f"{template.name} calls services that are not in the settings: "
                    f"{', '.join(installed.missing)}"
                )
            published = connection.execute(
                select(templates.c.hash).where(
                    templates.c.name == template.name, templates.c.version == template.version
                )
            ).scalar_one_or_none()
            if published is None:
                connection.execute(
                    insert(templates).values(
                        name=template.name,
                        version=template.version,
                        hash=installed.hash,
                        published_at=now,
                    )
                )
                log.append(
                    connection,
                    log.lock_head(connection, recovering=True),
                    now,
                    "template-published",
                    {
                        "name": template.name,
                        "version": template.version,
                        "hash": installed.hash,
                    },
                )
                new.append(f"{template.name} version {template.version}")
            elif published != installed.hash:
                raise CatalogError(
                    f"{template.name} version {template.version}, or the address of a service it "
                    "calls, was changed after it was published. Give it a new version."
                )
        return new

    return exchange.database.run(work)


def check_installed(exchange: Exchange) -> None:
    """The server refuses to start if a published template's code has changed."""

    def work(connection: Connection) -> None:
        for row in connection.execute(select(templates)):
            installed = exchange.library.get(row.name, row.version)
            if installed is not None and installed.hash != row.hash:
                raise CatalogError(
                    f"{row.name} version {row.version}, or the address of a service it calls, is "
                    "not what was published"
                )

    exchange.database.run(work)


def disable(exchange: Exchange, name: TemplateName, version: int) -> int:
    """Refuse new deals and cancel open ones. Deals already committing finish."""

    def work(connection: Connection) -> None:
        done = connection.execute(
            update(templates)
            .where(templates.c.name == name, templates.c.version == version)
            .values(enabled=False)
        )
        if done.rowcount == 0:
            raise CatalogError(f"{name} version {version} was never published")
        body: dict[str, JsonValue] = {"name": name, "version": version}
        head = log.lock_head(connection, recovering=True)
        log.append(connection, head, exchange.clock(), "template-disabled", body)

    exchange.database.run(work)
    # From here on nobody can draft, sign or commit such a deal, so this finds them all. If the
    # server stops halfway, the rest can only expire or be cancelled, and doing this again helps.
    found = exchange.database.run(
        lambda connection: deals.open_with_template(connection, name, version)
    )
    return agreements.cancel_each(exchange, found, "template-disabled")


def available(exchange: Exchange) -> tuple[TemplateInfo, ...]:
    def work(connection: Connection) -> tuple[TemplateInfo, ...]:
        rows = connection.execute(
            select(templates)
            .where(templates.c.enabled)
            .order_by(templates.c.name, templates.c.version)
        )
        found: list[TemplateInfo] = []
        for row in rows:
            installed = exchange.library.get(row.name, row.version)
            if installed is None:
                continue
            template = installed.template
            found.append(
                TemplateInfo(
                    name=template.name,
                    version=template.version,
                    hash=installed.hash,
                    about=template.about,
                    roles=(template.initiator, *template.others),
                    public=template.public,
                    continues=template.continues,
                    expires_after_seconds=int(template.expires_after.total_seconds()),
                    reversed_by=template.reversed_by,
                    terms=template.terms.model_json_schema(),
                )
            )
        return tuple(found)

    return exchange.database.run(work)


def listed_agents(exchange: Exchange) -> tuple[AgentInfo, ...]:
    def work(connection: Connection) -> tuple[AgentInfo, ...]:
        rows = connection.execute(
            select(agents).where(agents.c.listed).order_by(agents.c.name, agents.c.id).limit(1000)
        )
        return tuple(AgentInfo(id=row.id, principal=row.principal, name=row.name) for row in rows)

    return exchange.database.run(work)
