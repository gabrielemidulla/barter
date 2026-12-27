"""The numbers that alerts are made of.

Also what people see if the second copy is missing.
"""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

from opentelemetry import metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
import pytest

from tests.server import helpers
from tests.server.helpers import Trader, World
from tests.server.restore import Backup
from tests.server.test_worker import Shop
from transactor.protocol.changes import Revoke
from transactor.server.storage.database import Database
from transactor.server.worker.loop import Worker
from transactor.server.worker.metrics import Metrics
from transactor.simulation.fake_services import Fault


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch) -> Iterator[InMemoryMetricReader]:
    reader = InMemoryMetricReader()
    provider = MeterProvider([reader])
    monkeypatch.setattr(metrics, "get_meter", provider.get_meter)
    yield reader
    provider.shutdown()


def _numbers(reader: InMemoryMetricReader) -> dict[str, float]:
    data: Any = reader.get_metrics_data()
    return {
        ".".join([metric.name, *point.attributes.values()]): point.value
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        for point in metric.data.data_points
    }


def test_the_numbers_behind_the_alerts(
    world: World,
    atlas: Trader,
    nova: Trader,
    owner_url: str,
    reader: InMemoryMetricReader,
) -> None:
    shop = Shop(world, atlas, nova)
    watched = Metrics(world.exchange, has_list=True)
    shop.commit()
    world.clock.advance(timedelta(minutes=10))
    watched.measure()
    found = _numbers(reader)
    assert found["transactor.deals.committing"] == 1
    assert found["transactor.deals.stuck"] == 0
    assert found["transactor.jobs.waiting"] == 1
    assert found["transactor.jobs.lateness"] == 600
    assert found["transactor.open"] == 1
    assert found["transactor.archive.failing"] == 0
    assert found["transactor.copy.age"] < 5
    # Exported from the start, or nobody would hear that the list was never
    # written.
    assert found["transactor.recovery_list.age"] > 0

    shop.finish()
    Backup.take(world.exchange.database, owner_url).restore()
    watched.list_written()
    watched.measure()
    found = _numbers(reader)
    assert found["transactor.deals.committing"] == 0
    assert found["transactor.open"] == 0
    assert found["transactor.recovery_list.age"] < 5


def test_a_job_that_no_worker_can_do_gets_late(
    world: World, atlas: Trader, nova: Trader, reader: InMemoryMetricReader
) -> None:
    shop = Shop(world, atlas, nova)
    watched, worker = (
        Metrics(world.exchange),
        Worker(world.exchange, {}, threads=1),
    )
    shop.commit()
    for _ in range(10):
        worker.work_once()  # Puts it off each time.
        world.clock.advance(timedelta(minutes=1))
    watched.measure()
    assert _numbers(reader)["transactor.jobs.lateness"] == 600


def test_a_slow_service_is_not_late(
    world: World, atlas: Trader, nova: Trader, reader: InMemoryMetricReader
) -> None:
    """It may take as long as the deal says. After that the deal is stuck."""
    shop = Shop(world, atlas, nova)
    watched, worker = Metrics(world.exchange), shop.worker(threads=1)
    shop.payments.faults.extend([Fault.LOSE_CALL] * 100)
    deal = shop.commit()
    for _ in range(20):
        worker.work_once()
        watched.measure()
        assert _numbers(reader)["transactor.jobs.lateness"] <= 60
        world.clock.advance(timedelta(minutes=1))
    assert atlas.state(deal) == "committing"


def test_a_revocation_that_the_copy_does_not_confirm(
    world: World, atlas: Trader, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(_: Database, within: timedelta) -> bool:
        del within
        return False

    monkeypatch.setattr(Database, "is_copied", missing)
    page = atlas.owner.open(Revoke(agent=atlas.id, item="key"))
    done = world.http.post(
        "/confirm", data={"ticket": helpers.tickets(page)[0]}
    )
    assert done.status_code == 503
    assert "Done, but not confirmed" in done.text
    assert "Nothing was changed" not in done.text
    monkeypatch.undo()
    helpers.ok(atlas.owner.revoke(atlas, "key"))  # Safe to repeat.
