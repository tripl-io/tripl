"""PostgreSQL concurrency and lock-retention tests for metric-collection alert dispatch.

Verifies two properties SQLite cannot test (SQLite ignores advisory locks and
admits one writer):
1. Two concurrent ``_score_and_alert`` passes on the same project/metric produce
   exactly one NULL-scan delivery.
2. Rolling back a per-metric scoring savepoint does not release the project
   anomaly lock because the lock is acquired in the outer transaction first.

Skipped when ``TRIPL_TEST_PG_URL`` is unset; fails when
``TRIPL_TEST_PG_REQUIRED=1`` cannot reach PostgreSQL (see
``test_alert_digest_concurrency_pg``).
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from tripl.jobs.catalog import SEND_ALERT_DELIVERY
from tripl.models import Base
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_state import AlertRuleState
from tripl.models.domain_enums import (
    MetricKind,
    MetricStatus,
    ScanInterval,
)
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.worker_queue import WorkerJob
from tripl.services.signals.anomaly_lock import _ANOMALY_LOCK_NAMESPACE
from tripl.tests._pg_url import _engine_or_skip
from tripl.worker.tasks.metrics import detect as metrics_detect
from tripl.worker.tasks.metrics import metric_collect

pytestmark = pytest.mark.pg_concurrency


@pytest.fixture
def pg_session_factory() -> Iterator[sessionmaker[Session]]:
    engine = _engine_or_skip()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def _project_lock_key(project_id: uuid.UUID) -> int:
    return int.from_bytes(project_id.bytes[:4], "big", signed=True)


def _try_project_lock(factory: sessionmaker[Session], project_id: uuid.UUID) -> bool:
    """Attempt a non-blocking ``pg_try_advisory_xact_lock`` on a fresh session."""
    with factory() as probe:
        try:
            acquired = probe.execute(
                text("SELECT pg_try_advisory_xact_lock(:namespace, :key)"),
                {"namespace": _ANOMALY_LOCK_NAMESPACE, "key": _project_lock_key(project_id)},
            ).scalar()
            return bool(acquired)
        finally:
            probe.rollback()


def _seed_spiked_sql_metric(session: Session) -> tuple[uuid.UUID, uuid.UUID]:
    """Seed a scan-less project with a settled, recent metric spike and an alert rule."""
    # Recent enough to stay inside the 24h alert window, old enough to be settled
    # past the default 120-minute ingestion settling delay.
    spike_bucket = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=4)
    window_to = spike_bucket + timedelta(hours=1)

    project = Project(
        id=uuid.uuid4(),
        name="Metric Dispatch PG",
        slug=f"metric-dispatch-pg-{uuid.uuid4().hex[:8]}",
        description="",
        timezone="UTC",
    )
    settings = ProjectAnomalySettings(
        project_id=project.id,
        anomaly_detection_enabled=True,
        detect_metrics=True,
        sigma_threshold=3.0,
        min_expected_count=10,
    )
    destination = AlertDestination(
        id=uuid.uuid4(),
        project_id=project.id,
        type="slack",
        name="Ops Slack",
        enabled=True,
        webhook_url_encrypted="secret",
    )
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name="Metrics",
        enabled=True,
        include_project_total=False,
        include_event_types=False,
        include_events=False,
        include_metrics=True,
        notify_on_spike=True,
        notify_on_drop=True,
        min_percent_delta=0,
        min_absolute_delta=0,
        min_expected_count=0,
        cooldown_minutes=1440,
    )
    metric = MetricDefinition(
        id=uuid.uuid4(),
        project_id=project.id,
        name=f"orders-{uuid.uuid4().hex[:6]}",
        display_name="Orders",
        kind=MetricKind.sql,
        config={"metric_sql": "SELECT bucket_ts, value FROM t", "time_column": "bucket_ts"},
        interval=ScanInterval.h1,
        status=MetricStatus.active,
        anomaly_detection_enabled=True,
        last_collection_window_to=window_to,
        last_collected_at=window_to + timedelta(minutes=5),
    )
    # Flush parents before children so PostgreSQL FK checks pass immediately.
    session.add(project)
    session.flush()
    session.add_all([settings, destination, metric])
    session.flush()
    session.add(rule)
    session.flush()
    session.add_all(
        MetricValue(
            id=uuid.uuid4(),
            metric_definition_id=metric.id,
            scan_config_id=None,
            bucket=spike_bucket - timedelta(hours=age),
            value=400.0 if age == 0 else 20.0,
        )
        for age in range(60)
    )
    session.commit()
    return project.id, metric.id


def test_concurrent_score_and_alert_produces_exactly_one_delivery(
    pg_session_factory: sessionmaker[Session],
) -> None:
    """Two sessions scoring and dispatching one new anomaly at once mint one delivery."""
    with pg_session_factory() as session:
        project_id, metric_id = _seed_spiked_sql_metric(session)

    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def _run() -> None:
        try:
            with pg_session_factory() as session:
                barrier.wait(timeout=10.0)
                metric_collect._score_and_alert(
                    session, project_id, [metric_id], dispatch_alerts=True
                )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_run, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30.0)
        assert not thread.is_alive(), "concurrent score/alert thread hung"

    assert errors == []
    with pg_session_factory() as session:
        deliveries = session.scalars(select(AlertDelivery)).all()
        assert len(deliveries) == 1
        assert deliveries[0].scan_config_id is None
        states = session.scalars(select(AlertRuleState)).all()
        assert len(states) == 1
        assert states[0].scan_config_id is None
        assert states[0].is_active is True
        jobs = session.scalars(
            select(WorkerJob).where(WorkerJob.task_name == SEND_ALERT_DELIVERY.name)
        ).all()
        assert len(jobs) == 1


def test_scoring_savepoint_rollback_keeps_project_anomaly_lock_held(
    pg_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rolling back one metric's scoring savepoint leaves the outer project lock held."""
    with pg_session_factory() as session:
        project_id, failing_id = _seed_spiked_sql_metric(session)
        sibling = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project_id,
            name=f"sibling-{uuid.uuid4().hex[:6]}",
            display_name="Sibling",
            kind=MetricKind.sql,
            config={"metric_sql": "SELECT bucket_ts, value FROM t", "time_column": "bucket_ts"},
            interval=ScanInterval.h1,
            status=MetricStatus.active,
            anomaly_detection_enabled=True,
        )
        session.add(sibling)
        session.commit()
        sibling_id = sibling.id

    probe_results: list[bool] = []
    real_recalc = metrics_detect.recalculate_collected_metric_anomalies

    def _score_with_rollback_then_probe(
        session: Session, metric_definition_id: uuid.UUID, *, now: datetime
    ) -> int:
        if metric_definition_id == failing_id:
            # A real database error after a write: PostgreSQL aborts the
            # transaction, and only the savepoint brings it back.
            session.execute(
                delete(MetricValue).where(MetricValue.metric_definition_id == failing_id)
            )
            session.add(AlertDelivery(id=uuid.uuid4()))
            session.flush()
        # Runs in the same transaction AFTER the first metric's savepoint rolled
        # back: another session must still be blocked from taking the project lock.
        probe_results.append(_try_project_lock(pg_session_factory, project_id))
        return real_recalc(session, metric_definition_id, now=now)

    monkeypatch.setattr(
        metric_collect, "recalculate_collected_metric_anomalies", _score_with_rollback_then_probe
    )

    with pg_session_factory() as session:
        metric_collect._score_and_alert(
            session, project_id, [failing_id, sibling_id], dispatch_alerts=False
        )

    with pg_session_factory() as session:
        kept = select(func.count()).where(MetricValue.metric_definition_id == failing_id)
        assert session.scalar(kept) == 60, "the failed metric's write must be rolled back"
    assert probe_results == [False], (
        "project anomaly lock must stay held after a scoring savepoint rolls back"
    )
    assert _try_project_lock(pg_session_factory, project_id) is True, (
        "committing _score_and_alert must release the project anomaly lock"
    )
