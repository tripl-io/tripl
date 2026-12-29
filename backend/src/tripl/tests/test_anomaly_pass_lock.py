"""Anomaly passes of one project run one at a time.

Each pass ends by retagging the whole project's rows, so one that already holds
rows of its own must never meet another in the same state.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import Engine, delete, event, select, text, update
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import MetricKind, MetricStatus, ScanInterval
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.planned_event import PlannedEvent
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.schemas.metric_definition import MetricDefinitionUpdate, SqlMetricDefinition
from tripl.schemas.project_anomaly_settings import ProjectAnomalySettingsUpdate
from tripl.services.metrics import metric_definition_service
from tripl.services.signals import (
    anomaly_lock,
    detection_reset_service,
    holiday_calendar,
    planned_event_service,
    project_anomaly_settings_service,
)
from tripl.tests._collected_metrics import _NOW, _seed, _settled_end, _store
from tripl.tests._pg_app import _PgApp
from tripl.tests._pg_app import pg_app as pg_app
from tripl.tests._pg_url import _engine_or_skip
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.conftest import engine as async_engine
from tripl.worker.tasks import demo_runtime
from tripl.worker.tasks.metrics import detect

_END = _settled_end("1h")


def _collected(session: Session, metric: MetricDefinition) -> None:
    detect.recalculate_collected_metric_anomalies(session, metric.id, now=_NOW)


def _scan(session: Session, metric: MetricDefinition) -> None:
    config = session.scalars(
        select(ScanConfig).where(ScanConfig.project_id == metric.project_id)
    ).one()
    detect._recalculate_metric_anomalies(
        session, config, evaluation_start=_END - timedelta(hours=30), evaluation_end=_END
    )


_PASSES = {"collected metric": _collected, "scan": _scan}


def _seed_project(session: Session, *, enabled: bool = True) -> MetricDefinition:
    metric = _seed(session, spike_at=_END - timedelta(hours=1), enabled=enabled)
    source = DataSource(
        id=uuid.uuid4(),
        name=f"DS {uuid.uuid4().hex[:8]}",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    session.add(source)
    session.flush()
    session.add(
        ScanConfig(
            id=uuid.uuid4(),
            project_id=metric.project_id,
            data_source_id=source.id,
            name="Hourly",
            base_query="SELECT * FROM events",
            time_column="time",
            interval="1h",
        )
    )
    session.commit()
    _store(session, metric, _END - timedelta(hours=3))
    return metric


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("run", _PASSES.values(), ids=_PASSES.keys())
def test_the_lock_comes_before_the_first_anomaly_write(
    monkeypatch: pytest.MonkeyPatch,
    sync_engine: Engine,
    sync_session: Session,
    run: Callable[[Session, MetricDefinition], None],
    enabled: bool,
) -> None:
    steps: list[object] = []
    metric = _seed_project(sync_session, enabled=enabled)

    def _lock(_session: Session, project_id: uuid.UUID) -> None:
        steps.append(project_id)

    @event.listens_for(sync_engine, "before_cursor_execute")
    def _record(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if not statement.lstrip().upper().startswith("SELECT"):
            steps.append(statement)

    monkeypatch.setattr(detect, "lock_project_anomalies", _lock)
    run(sync_session, metric)

    assert steps[0] == metric.project_id
    assert steps.count(metric.project_id) == 1
    assert any("metric_anomalies" in str(step) for step in steps[1:])


@pytest.mark.postgres
@pytest.mark.parametrize("run", _PASSES.values(), ids=_PASSES.keys())
def test_a_waiting_pass_holds_no_anomaly_row(
    run: Callable[[Session, MetricDefinition], None],
) -> None:
    engine = _engine_or_skip()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    try:
        with sessions() as seeding:
            metric = _seed_project(seeding)
        with sessions() as holder, sessions() as waiter:
            detect.lock_project_anomalies(holder, metric.project_id)
            # Another project's pass is not held up.
            waiter.execute(text("SET LOCAL lock_timeout = '200ms'"))
            detect.lock_project_anomalies(waiter, uuid.uuid4())
            # The holder has every row too, so a waiter that wrote before asking
            # for the lock would fail on its own DELETE instead.
            holder.execute(update(MetricAnomaly).values(planned_event_id=None))
            with pytest.raises(OperationalError) as refused:
                run(waiter, metric)
            assert getattr(refused.value.orig, "sqlstate", None) == "55P03"
            assert "pg_advisory_xact_lock" in str(refused.value.statement)
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.mark.asyncio
async def test_planned_event_writes_lock_before_first_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slug = f"lock-pe-{uuid.uuid4().hex[:8]}"
    async with TestSessionLocal() as session:
        project = Project(name="Lock PE", slug=slug)
        session.add(project)
        await session.commit()
        project_id = project.id

    steps: list[object] = []

    async def _lock(_session: Any, pid: uuid.UUID) -> None:
        steps.append(pid)

    def _record(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if not statement.lstrip().upper().startswith("SELECT"):
            steps.append(statement)

    monkeypatch.setattr(planned_event_service, "lock_project_anomalies_for_request", _lock)
    event.listen(async_engine.sync_engine, "before_cursor_execute", _record)
    now = datetime.now(UTC)
    try:
        async with TestSessionLocal() as session:
            created = await planned_event_service.create_planned_event(
                session,
                slug,
                label="Sale",
                description=None,
                starts_at=now,
                ends_at=now + timedelta(hours=2),
                direction=None,
                scope_type=None,
                scope_ref=None,
                user_id=None,
            )
        assert steps[0] == project_id
        assert any("planned_events" in str(s) for s in steps[1:])
        assert any("metric_anomalies" in str(s) for s in steps[1:])

        steps.clear()
        async with TestSessionLocal() as session:
            loaded = await planned_event_service.lock_planned_event(session, slug, created.id)
            await planned_event_service.update_planned_event(session, loaded, {"label": "Big Sale"})
        assert steps[0] == project_id
        assert any("planned_events" in str(s) for s in steps[1:])
        assert any("metric_anomalies" in str(s) for s in steps[1:])

        steps.clear()
        async with TestSessionLocal() as session:
            loaded = await planned_event_service.lock_planned_event(session, slug, created.id)
            await planned_event_service.delete_planned_event(session, loaded)
        assert steps[0] == project_id
        assert any("planned_events" in str(s) for s in steps[1:])
        assert any("metric_anomalies" in str(s) for s in steps[1:])
    finally:
        event.remove(async_engine.sync_engine, "before_cursor_execute", _record)


def test_holiday_sync_locks_before_first_write(
    monkeypatch: pytest.MonkeyPatch,
    sync_engine: Engine,
    sync_session: Session,
) -> None:
    metric = _seed_project(sync_session, enabled=True)
    row = sync_session.scalar(
        select(ProjectAnomalySettings).where(ProjectAnomalySettings.project_id == metric.project_id)
    )
    assert row is not None
    row.holiday_country = "US"
    sync_session.commit()

    steps: list[object] = []

    def _lock(_session: Session, project_id: uuid.UUID) -> None:
        steps.append(project_id)

    @event.listens_for(sync_engine, "before_cursor_execute")
    def _record(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if not statement.lstrip().upper().startswith("SELECT"):
            steps.append(statement)

    monkeypatch.setattr(holiday_calendar, "lock_project_anomalies", _lock)
    changed = holiday_calendar.sync_project_holidays(sync_session, metric.project_id)
    assert changed is True
    assert steps[0] == metric.project_id
    assert any("planned_events" in str(s) for s in steps[1:])
    assert any("metric_anomalies" in str(s) for s in steps[1:])


@pytest.mark.asyncio
async def test_writers_act_on_the_rows_the_awaited_writer_left(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What another writer commits during the lock wait is what the request changes."""
    slug = "lock-stale"
    created = await client.post("/api/v1/projects", json={"name": "Stale", "slug": slug})
    assert created.status_code == 201, created.text
    project_id = uuid.UUID(created.json()["id"])
    base = f"/api/v1/projects/{slug}"
    planned = await client.post(
        f"{base}/planned-events",
        json={
            "label": "Sale",
            "starts_at": "2026-12-01T00:00:00Z",
            "ends_at": "2026-12-02T00:00:00Z",
        },
    )
    assert planned.status_code == 201, planned.text

    def _while_waiting(statement: Any) -> Callable[[Any, uuid.UUID], Any]:
        async def _lock(session: Any, _project_id: uuid.UUID) -> None:
            await session.execute(statement.execution_options(synchronize_session=False))

        return _lock

    monkeypatch.setattr(
        project_anomaly_settings_service,
        "lock_project_anomalies_for_request",
        _while_waiting(
            update(ProjectAnomalySettings)
            .where(ProjectAnomalySettings.project_id == project_id)
            .values(holiday_country="US")
        ),
    )
    cleared = await client.patch(f"{base}/anomaly-settings", json={"holiday_country": None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["holiday_country"] is None

    event_id = uuid.UUID(planned.json()["id"])
    monkeypatch.setattr(
        planned_event_service,
        "lock_project_anomalies_for_request",
        _while_waiting(delete(PlannedEvent).where(PlannedEvent.id == event_id)),
    )
    gone = await client.patch(f"{base}/planned-events/{event_id}", json={"label": "Late"})
    assert gone.status_code == 404, gone.text


@pytest.mark.asyncio
async def test_holiday_settings_update_locks_before_first_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slug = f"lock-hol-{uuid.uuid4().hex[:8]}"
    async with TestSessionLocal() as session:
        project = Project(name="Lock Hol", slug=slug)
        session.add(project)
        await session.flush()
        session.add(ProjectAnomalySettings(project_id=project.id))
        await session.commit()
        project_id = project.id

    steps: list[object] = []

    async def _lock_async(_session: Any, pid: uuid.UUID) -> None:
        steps.append(("async", pid))

    def _lock_sync(_session: Session, pid: uuid.UUID) -> None:
        steps.append(("sync", pid))

    def _record(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if not statement.lstrip().upper().startswith("SELECT"):
            steps.append(statement)

    monkeypatch.setattr(
        project_anomaly_settings_service, "lock_project_anomalies_for_request", _lock_async
    )
    monkeypatch.setattr(holiday_calendar, "lock_project_anomalies", _lock_sync)
    event.listen(async_engine.sync_engine, "before_cursor_execute", _record)
    try:
        async with TestSessionLocal() as session:
            await project_anomaly_settings_service.update_project_anomaly_settings(
                session, slug, ProjectAnomalySettingsUpdate(holiday_country="US")
            )
    finally:
        event.remove(async_engine.sync_engine, "before_cursor_execute", _record)

    assert steps[0] == ("async", project_id)
    assert any("project_anomaly_settings" in str(s) for s in steps[1:])
    assert any("planned_events" in str(s) for s in steps[1:])
    assert any("metric_anomalies" in str(s) for s in steps[1:])


def _refused_wait(sqlstate: str) -> DBAPIError:
    orig = Exception("refused")
    orig.sqlstate = sqlstate  # type: ignore[attr-defined]
    return DBAPIError("SELECT pg_advisory_xact_lock", {}, orig)


class _PostgresStub:
    """Enough of an ``AsyncSession`` on PostgreSQL to see the statements a lock sends."""

    def __init__(self, refusal: DBAPIError | None = None) -> None:
        self.refusal = refusal
        self.statements: list[str] = []

    def get_bind(self) -> Any:
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    async def execute(self, statement: Any) -> None:
        self.statements.append(str(statement))

    async def run_sync(self, _lock: Any, _project_id: uuid.UUID) -> None:
        self.statements.append("lock")
        if self.refusal is not None:
            raise self.refusal


@pytest.mark.asyncio
async def test_a_request_bounds_only_its_wait_for_the_lock() -> None:
    session = _PostgresStub()
    await anomaly_lock.lock_project_anomalies_for_request(session, uuid.uuid4())  # type: ignore[arg-type]
    assert session.statements == [
        "SET LOCAL lock_timeout = 5000",
        "lock",
        "SET LOCAL lock_timeout TO DEFAULT",
    ]


@pytest.mark.asyncio
async def test_a_request_answers_409_only_when_its_wait_ran_out() -> None:
    timed_out = _PostgresStub(_refused_wait("55P03"))
    with pytest.raises(HTTPException) as refused:
        await anomaly_lock.lock_project_anomalies_for_request(timed_out, uuid.uuid4())  # type: ignore[arg-type]
    assert refused.value.status_code == 409
    assert refused.value.detail == anomaly_lock.PASS_RUNNING_DETAIL

    with pytest.raises(DBAPIError):
        await anomaly_lock.lock_project_anomalies_for_request(
            _PostgresStub(_refused_wait("40P01")),  # type: ignore[arg-type]
            uuid.uuid4(),
        )


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_requests_answer_409_while_a_pass_holds_the_lock(
    pg_app: _PgApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(anomaly_lock, "REQUEST_LOCK_TIMEOUT_MS", 200)
    client = pg_app.client
    created = await client.post("/api/v1/projects", json={"name": "Busy", "slug": "busy"})
    assert created.status_code == 201, created.text
    project_id = uuid.UUID(created.json()["id"])
    base = "/api/v1/projects/busy"
    window = {
        "label": "Sale",
        "starts_at": "2026-12-01T00:00:00Z",
        "ends_at": "2026-12-02T00:00:00Z",
    }
    planned = await client.post(f"{base}/planned-events", json=window)
    assert planned.status_code == 201, planned.text
    event_url = f"{base}/planned-events/{planned.json()['id']}"
    settings_url = f"{base}/anomaly-settings"

    async with pg_app.sessions() as running:
        await running.run_sync(anomaly_lock.lock_project_anomalies, project_id)
        for refused in (
            await client.post(f"{base}/planned-events", json=window),
            await client.patch(event_url, json={"label": "Big sale"}),
            await client.delete(event_url),
            await client.patch(settings_url, json={"holiday_country": "US"}),
        ):
            assert refused.status_code == 409, refused.text
            assert refused.json()["detail"] == anomaly_lock.PASS_RUNNING_DETAIL
        # A save that retags nothing does not wait.
        other = await client.patch(settings_url, json={"sigma_threshold": 4})
        assert other.status_code == 200, other.text

    assert (await client.delete(event_url)).status_code == 204
    listed = await client.get(f"{base}/planned-events")
    assert listed.json() == []


# ── Anomaly-deleting writers ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_detection_reset_locks_before_deleting_anomalies_and_skips_dry_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slug = f"lock-reset-{uuid.uuid4().hex[:8]}"
    async with TestSessionLocal() as session:
        project = Project(name="Lock Reset", slug=slug)
        session.add(project)
        await session.commit()
        project_id = project.id

    steps: list[object] = []

    async def _lock(_session: Any, pid: uuid.UUID) -> None:
        steps.append(pid)

    def _record(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if not statement.lstrip().upper().startswith("SELECT"):
            steps.append(statement)

    monkeypatch.setattr(detection_reset_service, "lock_project_anomalies_for_request", _lock)
    event.listen(async_engine.sync_engine, "before_cursor_execute", _record)
    try:
        async with TestSessionLocal() as session:
            await detection_reset_service.reset_project_anomalies(
                session, project_id, before=None, after=None, dry_run=True
            )
        assert steps == []

        async with TestSessionLocal() as session:
            await detection_reset_service.reset_project_anomalies(
                session, project_id, before=None, after=None, dry_run=False
            )
        assert steps[0] == project_id
        assert any("metric_anomalies" in str(s) for s in steps[1:])
    finally:
        event.remove(async_engine.sync_engine, "before_cursor_execute", _record)


@pytest.mark.asyncio
async def test_metric_delete_locks_before_first_write_and_a_definition_change_does_not_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slug = f"lock-metric-{uuid.uuid4().hex[:8]}"
    async with TestSessionLocal() as session:
        project = Project(name="Lock Metric", slug=slug)
        source = DataSource(
            id=uuid.uuid4(),
            name=f"DS {uuid.uuid4().hex[:8]}",
            db_type="clickhouse",
            host="localhost",
            port=8123,
            database_name="default",
            username="default",
            password_encrypted="",
        )
        session.add_all([project, source])
        await session.flush()
        metric = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name="sql_rev",
            display_name="Revenue",
            kind=MetricKind.sql,
            config={"metric_sql": "SELECT ts, value FROM t1", "time_column": "ts"},
            data_source_id=source.id,
            interval=ScanInterval.h1,
            status=MetricStatus.active,
        )
        session.add(metric)
        await session.commit()
        project_id, metric_id, source_id = project.id, metric.id, source.id

    steps: list[object] = []

    async def _lock(_session: Any, pid: uuid.UUID) -> None:
        steps.append(("anomaly", pid))

    def _record(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if not statement.lstrip().upper().startswith("SELECT"):
            steps.append(statement)

    monkeypatch.setattr(metric_definition_service, "lock_project_anomalies_for_request", _lock)
    event.listen(async_engine.sync_engine, "before_cursor_execute", _record)
    try:
        async with TestSessionLocal() as session:
            await metric_definition_service.update_metric_definition(
                session,
                slug,
                metric_id,
                MetricDefinitionUpdate(
                    display_name="Net revenue",
                    definition=SqlMetricDefinition(
                        kind=MetricKind.sql,
                        data_source_id=source_id,
                        interval=ScanInterval.h1,
                        config={"metric_sql": "SELECT ts, value FROM t2", "time_column": "ts"},
                    ),
                ),
            )
        assert ("anomaly", project_id) not in steps
        # The row is written after its anomalies, the order a scoring pass locks them in.
        [anomalies_at] = [i for i, s in enumerate(steps) if "metric_anomalies" in str(s)]
        [row_at] = [i for i, s in enumerate(steps) if "UPDATE metric_definitions" in str(s)]
        assert anomalies_at < row_at

        # Metric delete takes anomaly lock before deleting anomalies.
        steps.clear()
        async with TestSessionLocal() as session:
            await metric_definition_service.delete_metric_definition(session, slug, metric_id)
        assert steps[0] == ("anomaly", project_id)
        assert any("metric_anomalies" in str(s) for s in steps[1:])
    finally:
        event.remove(async_engine.sync_engine, "before_cursor_execute", _record)


def test_demo_retention_prune_locks_before_first_delete(
    monkeypatch: pytest.MonkeyPatch,
    sync_engine: Engine,
    sync_session: Session,
) -> None:
    metric = _seed_project(sync_session, enabled=True)
    steps: list[object] = []

    def _lock(_session: Session, pid: uuid.UUID) -> None:
        steps.append(pid)

    @event.listens_for(sync_engine, "before_cursor_execute")
    def _record(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if not statement.lstrip().upper().startswith("SELECT"):
            steps.append(statement)

    monkeypatch.setattr(demo_runtime, "lock_project_anomalies", _lock)
    demo_runtime._prune_retention(sync_session, metric.project_id, datetime.now(UTC))

    assert steps[0] == metric.project_id
    assert any("metric_anomalies" in str(s) for s in steps[1:])
