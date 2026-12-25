"""Golden runs of ``execute_collect_metrics``: every row it writes, and its summary.

Nothing between the warehouse and the database is stubbed, so a refactor that
changes how the catalog sync, the chunks and the detection combine shows here.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, override

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

import tripl.worker.tasks.alerts  # noqa: F401  (loaded before the clock is frozen)
from tripl.config import settings
from tripl.core.adapters.registry import set_adapter_factory
from tripl.models.data_source import DataSource
from tripl.models.event import Event, EventStatus
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.models.variable_value import VariableValue, VariableValueKind
from tripl.tests._factories import make_alert_world
from tripl.tests._fake_warehouse import FakeWarehouse, Row
from tripl.tests._golden import Snapshot, check_golden, frozen_clock, load_golden, snapshot, written
from tripl.worker.tasks.metrics.shared_breakdown import fold_buckets
from tripl.worker.tasks.metrics.tasks import execute_collect_metrics

_NOW = datetime(2026, 1, 14, 12, 30, tzinfo=UTC)
_DAY = datetime(2026, 1, 14, tzinfo=UTC)
_HISTORY_HOURS = 10


def _at(hour: int) -> datetime:
    return _DAY + timedelta(hours=hour)


def _hour(hour: int, *rows: tuple[str, str, str, int]) -> list[Row]:
    return [(_at(hour), *row) for row in rows]


# (event_name, user_id, platform, count). ``Refund`` is archived in the plan and
# ``Checkout`` is new to it. user_id passes the cardinality threshold of 3.
_TRAFFIC = [
    *_hour(9, ("Login", "u1", "ios", 60), ("Login", "u2", "web", 40)),
    *_hour(
        10,
        ("Login", "u1", "ios", 500),
        ("Login", "u3", "web", 400),
        ("Checkout", "u4", "web", 7),
        ("Refund", "u4", "web", 5),
    ),
    *_hour(11, ("Login", "u2", "ios", 60), ("Login", "u5", "web", 40)),
]
# The same hours read later: 30 more logins arrived for 09:00, and ``Promo``, which
# the plan does not have, in the other two.
_LATE_TRAFFIC = [
    *_TRAFFIC,
    *_hour(9, ("Login", "u9", "ios", 30)),
    *_hour(10, ("Promo", "u7", "web", 3)),
    *_hour(11, ("Promo", "u8", "ios", 2)),
]
_REPLAY_WINDOW = (_at(9), _at(12))


class _Warehouse(FakeWarehouse):
    """Hourly traffic by event, user and platform, every read answered from it."""

    def __init__(self, traffic: list[Row]) -> None:
        super().__init__(
            columns={
                "time": "DateTime",
                "event_name": "String",
                "user_id": "String",
                "platform": "String",
            },
            count_rows=traffic,
            breakdown_count_rows=[(row[0], "platform", row[3], 0, *row[1:]) for row in traffic],
            full_breakdown_rows=fold_buckets(traffic),
        )

    def on_chunk(self, chunk_from: datetime) -> None:
        """Called before the counts of the chunk starting at ``chunk_from`` are read."""

    @override
    def get_time_bucketed_counts(self, *args: Any, **kwargs: Any) -> Any:
        answer = super().get_time_bucketed_counts(*args, **kwargs)
        self.on_chunk(self.calls_to("get_time_bucketed_counts")[-1]["time_from"])
        return answer

    def chunks_read(self) -> list[int]:
        return [call["time_from"].hour for call in self.calls_to("get_time_bucketed_counts")]


@pytest.fixture(autouse=True)
def _clock() -> Iterator[None]:
    with frozen_clock(_NOW):
        yield


@pytest.fixture(autouse=True)
def _settings_of_no_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """The settings the golden files show, whatever this environment sets."""
    monkeypatch.setattr(settings, "app_base_url", "https://tripl.example.com")
    monkeypatch.setattr(settings, "scan_row_limit_default", 50000)
    monkeypatch.setattr(settings, "metrics_row_limit_default", 100000)


@pytest.fixture
def config_id(sync_session: Session) -> uuid.UUID:
    """An hourly scan with ten hours of ``Login`` at 100 an hour, last collected at 10:40."""
    session = sync_session
    world = make_alert_world(
        session,
        channel="slack",
        project={"name": "Shop", "slug": "shop"},
        scan={
            "time_column": "time",
            "cardinality_threshold": 3,
            "platform_column": "platform",
            "event_name_format": "{event_name}",
        },
        rule={"cooldown_minutes": 0},
    )
    config = world.scan
    session.add(
        ProjectAnomalySettings(
            project_id=world.project.id,
            anomaly_detection_enabled=True,
            anomaly_ingestion_settling_minutes=60,
        )
    )
    event_type = EventType(
        id=uuid.uuid4(), project_id=world.project.id, name="app", display_name="App", description=""
    )
    session.add(event_type)
    session.flush()
    config.event_type_id = event_type.id
    session.get_one(DataSource, config.data_source_id).name = "Warehouse"
    session.add_all(
        FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=event_type.id,
            name=column,
            display_name=column,
            field_type="string",
        )
        for column in ("event_name", "user_id")
    )
    login, refund = (
        Event(
            id=uuid.uuid4(),
            project_id=world.project.id,
            event_type_id=event_type.id,
            name=name,
            source_name=name,
            description="",
            status=status,
        )
        for name, status in (
            ("Login", EventStatus.implemented),
            ("Refund", EventStatus.archived),
        )
    )
    session.add_all([login, refund])
    session.flush()
    first = _at(10) - timedelta(hours=_HISTORY_HOURS)
    for hour in range(_HISTORY_HOURS + 1):
        bucket = first + timedelta(hours=hour)
        count = 100 if bucket < _at(10) else 40
        session.add_all(
            EventMetric(
                id=uuid.uuid4(), scan_config_id=config.id, bucket=bucket, count=count, **ids
            )
            for ids in ({"event_id": login.id}, {"event_type_id": event_type.id})
        )
    session.add(
        ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.completed.value,
            completed_at=_at(10) + timedelta(minutes=40),
            result_summary={
                "mode": "metrics_collection",
                "time_from": first.isoformat(),
                "time_to": _at(10).isoformat(),
            },
        )
    )
    session.commit()
    return config.id


def _add_job(factory: sessionmaker[Session], config_id: uuid.UUID) -> uuid.UUID:
    with factory() as session:
        job = ScanJob(id=uuid.uuid4(), scan_config_id=config_id, status=ScanJobStatus.pending.value)
        session.add(job)
        session.commit()
        return job.id


def _collect(
    factory: sessionmaker[Session],
    config_id: uuid.UUID,
    job_id: uuid.UUID,
    warehouse: FakeWarehouse,
    *,
    window: tuple[datetime, datetime] | None = None,
) -> tuple[dict[str, object], list[str]]:
    """The run's summary and the alert deliveries it handed over to be sent."""
    set_adapter_factory(lambda _source: warehouse)
    deliveries: list[str] = []
    with factory() as session:
        summary = execute_collect_metrics(
            session,
            str(config_id),
            str(job_id),
            window[0].isoformat() if window else None,
            window[1].isoformat() if window else None,
            enqueue_delivery=deliveries.append,
        )
    return summary, deliveries


def _snapshot(factory: sessionmaker[Session]) -> Snapshot:
    with factory() as session:
        return snapshot(session)


def _counts(factory: sessionmaker[Session]) -> dict[tuple[str, int], int]:
    """Stored counts of the three collected hours by event name; ``app`` is the type."""
    with factory() as session:
        rows = session.execute(
            select(func.coalesce(Event.name, EventType.name), EventMetric.bucket, EventMetric.count)
            .outerjoin(Event, Event.id == EventMetric.event_id)
            .outerjoin(EventType, EventType.id == EventMetric.event_type_id)
            .where(EventMetric.bucket >= _at(9))
        ).all()
    counts = {(name, bucket.hour): count for name, bucket, count in rows}
    assert len(counts) == len(rows), "a series holds two rows for one bucket"
    return counts


_COLLECTED = {
    ("Login", 9): 100,
    ("app", 9): 100,
    ("Login", 10): 900,
    ("Checkout", 10): 7,
    ("app", 10): 912,
    ("Login", 11): 100,
    ("app", 11): 100,
}
_REPLAYED = {
    **_COLLECTED,
    ("Login", 9): 130,
    ("app", 9): 130,
    ("app", 10): 915,
    ("app", 11): 102,
}


def test_scheduled(sync_session_factory: sessionmaker[Session], config_id: uuid.UUID) -> None:
    warehouse = _Warehouse(_TRAFFIC)
    before = _snapshot(sync_session_factory)
    job_id = _add_job(sync_session_factory, config_id)

    summary, deliveries = _collect(sync_session_factory, config_id, job_id, warehouse)

    assert _counts(sync_session_factory) == _COLLECTED
    assert len(warehouse.calls_to("get_time_bucketed_counts")) == 1
    assert not warehouse.calls_to("get_full_breakdown")
    assert len(deliveries) == 1
    with sync_session_factory() as session:
        assert session.get_one(ScanJob, job_id).result_summary == summary
    check_golden("collect_metrics_scheduled", written(before, _snapshot(sync_session_factory)))


def _read_an_hour_at_a_time(factory: sessionmaker[Session], config_id: uuid.UUID) -> None:
    with factory() as session:
        session.get_one(ScanConfig, config_id).replay_chunk_interval = "1h"
        session.commit()


@pytest.fixture
def collected(sync_session_factory: sessionmaker[Session], config_id: uuid.UUID) -> uuid.UUID:
    """The scan after its scheduled run, now set to read an hour at a time."""
    job_id = _add_job(sync_session_factory, config_id)
    _collect(sync_session_factory, config_id, job_id, _Warehouse(_TRAFFIC))
    _read_an_hour_at_a_time(sync_session_factory, config_id)
    return config_id


def test_replay(sync_session_factory: sessionmaker[Session], collected: uuid.UUID) -> None:
    warehouse = _Warehouse(_LATE_TRAFFIC)
    before = _snapshot(sync_session_factory)
    job_id = _add_job(sync_session_factory, collected)

    _collect(sync_session_factory, collected, job_id, warehouse, window=_REPLAY_WINDOW)

    assert _counts(sync_session_factory) == _REPLAYED
    assert warehouse.chunks_read() == [9, 10, 11]
    check_golden("collect_metrics_replay", written(before, _snapshot(sync_session_factory)))


def test_replay_counts_values_of_every_chunk(
    sync_session_factory: sessionmaker[Session], collected: uuid.UUID
) -> None:
    """The stored sample is full after the first chunk; the count goes on."""
    traffic = [
        row
        for hour in (9, 10, 11)
        for row in _hour(hour, *(("Login", f"h{hour}u{user}", "web", 1) for user in range(15)))
    ]
    job_id = _add_job(sync_session_factory, collected)

    _collect(sync_session_factory, collected, job_id, _Warehouse(traffic), window=_REPLAY_WINDOW)

    with sync_session_factory() as session:
        stored = session.scalars(
            select(VariableValue)
            .join(Event, Event.id == VariableValue.event_id)
            .where(Event.name == "Login")
        ).one()
        assert len(stored.values) == 20
        assert stored.observed_count == 5 + 45
        summary = session.get_one(ScanJob, job_id).result_summary
        assert summary is not None
        assert summary["variable_values_touched"] == 1


@pytest.mark.parametrize(
    ("stored_kind", "threshold"),
    [
        pytest.param(VariableValueKind.low, 24, id="demoted-in-the-first-chunk"),
        pytest.param(VariableValueKind.low, 30, id="demoted-in-the-second-chunk"),
        pytest.param(VariableValueKind.low, 35, id="demoted-in-the-last-chunk"),
        pytest.param(VariableValueKind.low, 100, id="stays-low"),
        pytest.param(VariableValueKind.high, 3, id="high-above-the-sample-cap"),
    ],
)
@pytest.mark.parametrize("chunk_interval", ["1h", None])
def test_replay_counts_stored_values_the_sample_drops(
    sync_session_factory: sessionmaker[Session],
    collected: uuid.UUID,
    stored_kind: VariableValueKind,
    threshold: int,
    chunk_interval: str | None,
) -> None:
    """The count is stored plus new values, however the replay is chunked."""
    stored_values = [f"s{index}" for index in range(22)]
    login_context = (
        select(VariableValue)
        .join(Event, Event.id == VariableValue.event_id)
        .where(Event.name == "Login")
    )
    with sync_session_factory() as session:
        config = session.get_one(ScanConfig, collected)
        config.cardinality_threshold = threshold
        config.replay_chunk_interval = chunk_interval
        context = session.scalars(login_context).one()
        context.value_kind = stored_kind.value
        context.values = stored_values
        context.observed_count = len(stored_values)
        session.commit()
    traffic = [
        row
        for hour in (9, 10, 11)
        for row in _hour(hour, *(("Login", f"h{hour}u{user}", "web", 1) for user in range(5)))
    ]
    job_id = _add_job(sync_session_factory, collected)

    _collect(sync_session_factory, collected, job_id, _Warehouse(traffic), window=_REPLAY_WINDOW)

    with sync_session_factory() as session:
        context = session.scalars(login_context).one()
        assert context.observed_count == 22 + 15
        if threshold == 100:
            assert context.value_kind == VariableValueKind.low.value
            assert len(context.values) == 22 + 15
        else:
            assert context.value_kind == VariableValueKind.high.value
            assert context.values == stored_values[:20]


class _WorkerKilled(BaseException):
    """The process dies: no handler runs, and the job stays ``running``."""


class _FailingWarehouse(_Warehouse):
    """Raises when the chunk starting at ``hour`` is read."""

    def __init__(self, traffic: list[Row], *, hour: int, error: BaseException) -> None:
        super().__init__(traffic)
        self._hour = hour
        self._error = error

    @override
    def on_chunk(self, chunk_from: datetime) -> None:
        if chunk_from.hour == self._hour:
            raise self._error


def test_resumed_replay(sync_session_factory: sessionmaker[Session], collected: uuid.UUID) -> None:
    """A worker killed in the third chunk; the next one reads that chunk only.

    What a run keeps in memory until it ends is lost with the first worker: the
    summary's counters and the shadow count of the earlier chunks.
    """
    before = _snapshot(sync_session_factory)
    job_id = _add_job(sync_session_factory, collected)
    killed = _FailingWarehouse(_LATE_TRAFFIC, hour=11, error=_WorkerKilled())
    with pytest.raises(_WorkerKilled):
        _collect(sync_session_factory, collected, job_id, killed, window=_REPLAY_WINDOW)
    warehouse = _Warehouse(_LATE_TRAFFIC)

    _collect(sync_session_factory, collected, job_id, warehouse, window=_REPLAY_WINDOW)

    assert _counts(sync_session_factory) == _REPLAYED
    assert warehouse.chunks_read() == [11]
    changes = written(before, _snapshot(sync_session_factory))
    uninterrupted = load_golden("collect_metrics_replay")
    assert {
        table
        for table in changes.keys() | uninterrupted.keys()
        if changes.get(table) != uninterrupted.get(table)
    } == {"scan_jobs", "shadow_event_candidates"}
    check_golden("collect_metrics_resumed_replay", changes)


type _Chunked = tuple[uuid.UUID, str, tuple[datetime, datetime] | None]


@pytest.fixture(params=["scheduled", "replay"])
def chunked(
    request: pytest.FixtureRequest,
    sync_session_factory: sessionmaker[Session],
    config_id: uuid.UUID,
) -> _Chunked:
    """A scan about to read 09:00, 10:00 and 11:00 as three chunks, either way."""
    if request.param == "replay":
        return request.getfixturevalue("collected"), "replay", _REPLAY_WINDOW
    _read_an_hour_at_a_time(sync_session_factory, config_id)
    return config_id, "scheduled", None


def test_failure_in_the_second_chunk(
    sync_session_factory: sessionmaker[Session], chunked: _Chunked
) -> None:
    """The first chunk stays; the second and third keep what they held before."""
    config_id, mode, window = chunked
    before = _snapshot(sync_session_factory)
    stored = _counts(sync_session_factory)
    job_id = _add_job(sync_session_factory, config_id)
    warehouse = _FailingWarehouse(_LATE_TRAFFIC, hour=10, error=TimeoutError("read timed out"))

    with pytest.raises(TimeoutError):
        _collect(
            sync_session_factory,
            config_id,
            job_id,
            warehouse,
            window=window,
        )

    assert _counts(sync_session_factory) == {
        **stored,
        ("Login", 9): 130,
        ("app", 9): 130,
    }
    check_golden(f"collect_metrics_failed_{mode}", written(before, _snapshot(sync_session_factory)))


class _CancellingWarehouse(_Warehouse):
    """A user stops ``job_id`` while the second chunk is being read."""

    def __init__(
        self, traffic: list[Row], *, factory: sessionmaker[Session], job_id: uuid.UUID
    ) -> None:
        super().__init__(traffic)
        self._factory = factory
        self._job_id = job_id

    @override
    def on_chunk(self, chunk_from: datetime) -> None:
        if chunk_from.hour == 10:
            with self._factory() as session:
                session.get_one(ScanJob, self._job_id).status = ScanJobStatus.cancelled.value
                session.commit()


def test_cancelled_during_the_second_chunk(
    sync_session_factory: sessionmaker[Session], chunked: _Chunked
) -> None:
    """The chunk being read is finished and kept; the third is never read."""
    config_id, mode, window = chunked
    before = _snapshot(sync_session_factory)
    stored = _counts(sync_session_factory)
    job_id = _add_job(sync_session_factory, config_id)
    warehouse = _CancellingWarehouse(_LATE_TRAFFIC, factory=sync_session_factory, job_id=job_id)

    summary, deliveries = _collect(
        sync_session_factory,
        config_id,
        job_id,
        warehouse,
        window=window,
    )

    assert summary == {"cancelled": True, "scan_config_id": str(config_id)}
    assert deliveries == []
    assert warehouse.chunks_read() == [9, 10]
    second_chunk = {("Login", 10): 900, ("Checkout", 10): 7, ("app", 10): 915}
    if mode == "scheduled":
        second_chunk["Promo", 10] = 3
    assert _counts(sync_session_factory) == {
        **stored,
        ("Login", 9): 130,
        ("app", 9): 130,
        **second_chunk,
    }
    check_golden(
        f"collect_metrics_cancelled_{mode}", written(before, _snapshot(sync_session_factory))
    )
