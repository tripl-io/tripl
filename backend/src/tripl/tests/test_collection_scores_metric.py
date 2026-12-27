"""Collecting a fact or SQL metric scores and dispatches it, even without a scan."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.jobs.catalog import RESOLVE_PAGERDUTY_INCIDENTS, SEND_ALERT_DELIVERY
from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_filter import AlertRuleFilter
from tripl.models.alert_rule_state import AlertRuleState
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import (
    AnomalyDirection,
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricScopeType,
    MetricStatus,
    ScanInterval,
)
from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.notification import Notification
from tripl.models.organization import DEFAULT_ORG_ID, OrganizationMember
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.project_member import ProjectMember
from tripl.models.scan_config import ScanConfig
from tripl.models.subscription import Subscription
from tripl.models.user import User
from tripl.models.worker_queue import WorkerJob
from tripl.schemas.metric_definition import (
    EventCompositionMetricDefinition,
    MetricDefinitionBulkUpdate,
    MetricDefinitionUpdate,
)
from tripl.schemas.scan_config import ScanConfigUpdate
from tripl.services.alerting import rule_state_closing
from tripl.services.metrics import metric_definition_service
from tripl.services.scans import datasource_service, scan_service
from tripl.tests._fact_metrics import (
    B10,
    B10_UTC,
    B11,
    B11_UTC,
    _BatchAdapter,
    _make_single_metric,
    _patch,
    _seed_fact_table,
    _seed_project_and_ds,
    _values_for,
)
from tripl.tests._fake_warehouse import FakeWarehouse
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.demo import pipeline as demo_pipeline
from tripl.worker.exceptions import SoftTimeLimitExceeded
from tripl.worker.tasks import notification_producers
from tripl.worker.tasks.metrics import detect as metrics_detect
from tripl.worker.tasks.metrics import dispatch as metrics_dispatch
from tripl.worker.tasks.metrics import metric_collect
from tripl.worker.tasks.metrics import schedule as metrics_schedule

_KINDS = ["fact batch", "sql"]


def _seed(factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, kind: str) -> uuid.UUID:
    """A metric with a flat history whose next collection brings a spike at 11:00."""
    with factory() as session:
        project, source = _seed_project_and_ds(session)
        adapter: _BatchAdapter | FakeWarehouse
        if kind == "sql":
            metric = MetricDefinition(
                id=uuid.uuid4(),
                project_id=project.id,
                name="sql-metric",
                display_name="Sessions",
                kind=MetricKind.sql,
                config={"metric_sql": "SELECT bucket_ts, value FROM t", "time_column": "bucket_ts"},
                data_source_id=source.id,
                interval=ScanInterval.h1,
                status=MetricStatus.active,
            )
            session.add(metric)
            adapter = FakeWarehouse(preview=(["bucket_ts", "value"], [(B10, 20), (B11, 400)]))
        else:
            table = _seed_fact_table(session, project, source)
            metric = _make_single_metric(
                session, project, table, aggregation=MetricAggregation.count, config={}
            )
            adapter = _BatchAdapter(
                spec_values={
                    (table.sql, MetricAggregation.count, None, None): {B10: 20.0, B11: 400.0}
                }
            )
        session.add(
            ProjectAnomalySettings(
                project_id=project.id,
                anomaly_detection_enabled=True,
                sigma_threshold=3.0,
                min_expected_count=10,
            )
        )
        session.flush()
        session.add_all(
            MetricValue(
                id=uuid.uuid4(),
                metric_definition_id=metric.id,
                scan_config_id=None,
                bucket=B10_UTC - timedelta(hours=age),
                value=20.0,
            )
            for age in range(1, 60)
        )
        session.commit()
        _patch(monkeypatch, factory, adapter)  # type: ignore[arg-type]
        return metric.id


def _collect(kind: str, metric_id: uuid.UUID) -> None:
    if kind == "sql":
        metric_collect.collect_metric_definitions.run(str(metric_id))
    else:
        metric_collect.collect_fact_metrics_batch.run([str(metric_id)])


def _assert_collected(session: Session, metric_id: uuid.UUID) -> None:
    metric = session.get(MetricDefinition, metric_id)
    assert metric is not None
    assert (metric.last_collection_status, metric.last_collection_error) == ("success", None)
    assert {(B10_UTC, 20.0), (B11_UTC, 400.0)} <= _values_for(session, metric_id)


@pytest.mark.parametrize("kind", _KINDS)
def test_a_spike_is_an_anomaly_as_soon_as_it_is_collected(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    metric_id = _seed(sync_session_factory, monkeypatch, kind)

    _collect(kind, metric_id)

    with sync_session_factory() as session:
        _assert_collected(session, metric_id)
        [anomaly] = session.scalars(select(MetricAnomaly)).all()
        assert (anomaly.scope_type, anomaly.scope_ref) == ("metric", str(metric_id))
        assert (anomaly.bucket, anomaly.direction) == (B11_UTC, "spike")


@pytest.mark.parametrize("error", [RuntimeError("scorer"), SoftTimeLimitExceeded()])
@pytest.mark.parametrize("kind", _KINDS)
def test_a_failed_scoring_never_fails_the_collection(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    error: Exception,
) -> None:
    metric_id = _seed(sync_session_factory, monkeypatch, kind)

    def _fail(*_args: object, **_kwargs: object) -> int:
        raise error

    monkeypatch.setattr(metric_collect, "recalculate_collected_metric_anomalies", _fail)

    if isinstance(error, SoftTimeLimitExceeded):
        # The worker's time limit still ends the task.
        with pytest.raises(SoftTimeLimitExceeded):
            _collect(kind, metric_id)
    else:
        _collect(kind, metric_id)

    with sync_session_factory() as session:
        _assert_collected(session, metric_id)
        assert session.scalars(select(MetricAnomaly)).all() == []


# ── Alert dispatch from metric collection (no scan required) ─────────────────


def _fail_a_flush(session: Session) -> None:
    """Break the session the way a constraint does; only a savepoint can undo it."""
    session.add(AlertDelivery(id=uuid.uuid4()))
    session.flush()


def _recent_anchor() -> datetime:
    """UTC hour 8 hours ago: settled past default 120m delay and inside 24h window."""
    return datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=8)


def _add_alert_rule(
    session: Session,
    project_id: uuid.UUID,
    *,
    channel: str = "slack",
    cooldown_minutes: int = 60,
    include_metrics: bool = True,
) -> AlertRule:
    destination = AlertDestination(
        id=uuid.uuid4(),
        project_id=project_id,
        type=channel,
        name=f"{channel.title()} Dest",
        enabled=True,
        webhook_url_encrypted="secret",
    )
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name="Metrics Rule",
        enabled=True,
        include_project_total=False,
        include_event_types=False,
        include_events=False,
        include_schema_drifts=False,
        include_distribution_drifts=False,
        include_release_regressions=False,
        include_metrics=include_metrics,
        notify_on_spike=True,
        notify_on_drop=True,
        min_percent_delta=0,
        min_absolute_delta=0,
        min_expected_count=0,
        cooldown_minutes=cooldown_minutes,
    )
    session.add_all([destination, rule])
    session.flush()
    return rule


def _seed_recent_alertable(
    factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    *,
    channel: str = "slack",
    cooldown_minutes: int = 60,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, datetime, str]:
    """Seed a scan-less project with a recent settled spike and an alert rule.

    Returns ``(project_id, metric_id, rule_id, base_utc, fact_sql)``.
    """
    base = _recent_anchor()
    b0 = base.replace(tzinfo=None)
    b1 = (base + timedelta(hours=1)).replace(tzinfo=None)
    fact_sql = "SELECT ts, amount, user_id, country FROM revenue"
    with factory() as session:
        project, source = _seed_project_and_ds(session)
        adapter: _BatchAdapter | FakeWarehouse
        if kind == "sql":
            metric = MetricDefinition(
                id=uuid.uuid4(),
                project_id=project.id,
                name=f"sql-{uuid.uuid4().hex[:6]}",
                display_name="Sessions",
                kind=MetricKind.sql,
                config={"metric_sql": "SELECT bucket_ts, value FROM t", "time_column": "bucket_ts"},
                data_source_id=source.id,
                interval=ScanInterval.h1,
                status=MetricStatus.active,
            )
            session.add(metric)
            adapter = FakeWarehouse(preview=(["bucket_ts", "value"], [(b0, 20), (b1, 400)]))
        else:
            table = _seed_fact_table(session, project, source, sql=fact_sql)
            metric = _make_single_metric(
                session, project, table, aggregation=MetricAggregation.count, config={}
            )
            adapter = _BatchAdapter(
                spec_values={(fact_sql, MetricAggregation.count, None, None): {b0: 20.0, b1: 400.0}}
            )
        session.add(
            ProjectAnomalySettings(
                project_id=project.id,
                anomaly_detection_enabled=True,
                detect_metrics=True,
                sigma_threshold=3.0,
                min_expected_count=10,
            )
        )
        rule = _add_alert_rule(
            session, project.id, channel=channel, cooldown_minutes=cooldown_minutes
        )
        session.flush()
        session.add_all(
            MetricValue(
                id=uuid.uuid4(),
                metric_definition_id=metric.id,
                scan_config_id=None,
                bucket=base - timedelta(hours=age),
                value=20.0,
            )
            for age in range(1, 60)
        )
        session.commit()
        _patch(
            monkeypatch,
            factory,
            adapter,  # type: ignore[arg-type]
            window=(base, base + timedelta(hours=2)),
        )
        return project.id, metric.id, rule.id, base, fact_sql


def _set_adapter_values(
    factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    fact_sql: str,
    pairs: list[tuple[datetime, float]],
    window: tuple[datetime, datetime],
) -> None:
    naive_pairs = [(ts.replace(tzinfo=None), value) for ts, value in pairs]
    adapter: _BatchAdapter | FakeWarehouse
    if kind == "sql":
        adapter = FakeWarehouse(preview=(["bucket_ts", "value"], naive_pairs))
    else:
        adapter = _BatchAdapter(
            spec_values={(fact_sql, MetricAggregation.count, None, None): dict(naive_pairs)}
        )
    _patch(monkeypatch, factory, adapter, window=window)  # type: ignore[arg-type]


@pytest.mark.parametrize("kind", _KINDS)
def test_spike_collected_via_worker_creates_null_scan_delivery_job_and_state(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    """Worker collection creates one NULL-scan delivery, one send job, one open state."""
    project_id, metric_id, rule_id, base, _sql = _seed_recent_alertable(
        sync_session_factory, monkeypatch, kind
    )

    _collect(kind, metric_id)

    with sync_session_factory() as session:
        [delivery] = session.scalars(select(AlertDelivery)).all()
        assert delivery.project_id == project_id
        assert delivery.scan_config_id is None
        assert delivery.scan_job_id is None
        assert delivery.rule_id == rule_id
        assert delivery.matched_count == 1
        assert delivery.payload_snapshot is not None
        assert delivery.payload_snapshot["scan_name"] is None

        [item] = session.scalars(select(AlertDeliveryItem)).all()
        assert (item.scope_type, item.scope_ref) == ("metric", str(metric_id))
        assert item.bucket == base + timedelta(hours=1)

        [job] = session.scalars(
            select(WorkerJob).where(WorkerJob.task_name == SEND_ALERT_DELIVERY.name)
        ).all()
        assert job.args_json == [str(delivery.id)]

        [state] = session.scalars(select(AlertRuleState)).all()
        assert state.scan_config_id is None
        assert (state.scope_type, state.scope_ref) == ("metric", str(metric_id))
        assert state.is_active is True


@pytest.mark.parametrize("kind", _KINDS)
def test_recollecting_same_bucket_sends_nothing_and_newer_bucket_respects_cooldown(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    """Same bucket sends nothing; newer anomalous bucket sends only after cooldown."""
    _project_id, metric_id, _rule_id, base, fact_sql = _seed_recent_alertable(
        sync_session_factory, monkeypatch, kind, cooldown_minutes=60
    )

    _collect(kind, metric_id)

    # Simulate the first delivery having been sent right now.
    with sync_session_factory() as session:
        [delivery] = session.scalars(select(AlertDelivery)).all()
        delivery.status = AlertDeliveryStatus.sent.value
        [state] = session.scalars(select(AlertRuleState)).all()
        state.last_notified_at = datetime.now(UTC)
        session.commit()

    # Re-collecting the same anomalous bucket sends nothing.
    _collect(kind, metric_id)
    with sync_session_factory() as session:
        assert len(session.scalars(select(AlertDelivery)).all()) == 1

    # A newer anomalous bucket inside the cooldown window still sends nothing.
    _set_adapter_values(
        sync_session_factory,
        monkeypatch,
        kind,
        fact_sql,
        [(base + timedelta(hours=1), 400.0), (base + timedelta(hours=2), 450.0)],
        window=(base + timedelta(hours=1), base + timedelta(hours=3)),
    )
    _collect(kind, metric_id)
    with sync_session_factory() as session:
        assert len(session.scalars(select(AlertDelivery)).all()) == 1
        [state] = session.scalars(select(AlertRuleState)).all()
        assert state.last_anomaly_bucket == base + timedelta(hours=2)
        # Age the cooldown clock past cooldown_minutes.
        state.last_notified_at = datetime.now(UTC) - timedelta(hours=2)
        session.commit()

    # After cooldown elapses, a newer anomalous bucket sends a second NULL-scan delivery.
    _set_adapter_values(
        sync_session_factory,
        monkeypatch,
        kind,
        fact_sql,
        [(base + timedelta(hours=2), 450.0), (base + timedelta(hours=3), 5000.0)],
        window=(base + timedelta(hours=2), base + timedelta(hours=4)),
    )
    _collect(kind, metric_id)
    with sync_session_factory() as session:
        deliveries = session.scalars(select(AlertDelivery)).all()
        assert len(deliveries) == 2
        assert all(delivery.scan_config_id is None for delivery in deliveries)
        jobs = session.scalars(
            select(WorkerJob).where(WorkerJob.task_name == SEND_ALERT_DELIVERY.name)
        ).all()
        assert len(jobs) == 2


@pytest.mark.parametrize("kind", _KINDS)
def test_recovered_metric_closes_state_and_queues_pagerduty_resolve(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    """Recovery closes the rule state and queues a PagerDuty resolve."""
    _project_id, metric_id, _rule_id, base, fact_sql = _seed_recent_alertable(
        sync_session_factory, monkeypatch, kind, channel="pagerduty"
    )

    _collect(kind, metric_id)
    with sync_session_factory() as session:
        [state] = session.scalars(select(AlertRuleState)).all()
        assert state.is_active is True

    # Collect normal buckets past the default 2-hour settling lag so the incident recovers.
    _set_adapter_values(
        sync_session_factory,
        monkeypatch,
        kind,
        fact_sql,
        [
            (base + timedelta(hours=2), 20.0),
            (base + timedelta(hours=3), 20.0),
            (base + timedelta(hours=4), 20.0),
        ],
        window=(base + timedelta(hours=2), base + timedelta(hours=5)),
    )
    _collect(kind, metric_id)

    with sync_session_factory() as session:
        [state] = session.scalars(select(AlertRuleState)).all()
        assert state.is_active is False
        assert state.closed_at is not None
        resolves = session.scalars(
            select(WorkerJob).where(WorkerJob.task_name == RESOLVE_PAGERDUTY_INCIDENTS.name)
        ).all()
        assert len(resolves) == 1


def test_metric_pass_leaves_other_metric_and_lifecycle_states_open(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dispatching metric A does not close metric B's or lifecycle's open states."""
    base = _recent_anchor()
    fact_sql = "SELECT ts, amount, user_id, country FROM revenue"
    with sync_session_factory() as session:
        project, source = _seed_project_and_ds(session)
        table = _seed_fact_table(session, project, source, sql=fact_sql)
        metric_a = _make_single_metric(
            session, project, table, aggregation=MetricAggregation.count, config={}
        )
        metric_b = _make_single_metric(
            session,
            project,
            table,
            aggregation=MetricAggregation.sum,
            config={"measure_column": "amount"},
        )
        session.add(
            ProjectAnomalySettings(
                project_id=project.id,
                anomaly_detection_enabled=True,
                detect_metrics=True,
                sigma_threshold=3.0,
                min_expected_count=10,
            )
        )
        rule = _add_alert_rule(session, project.id)
        session.add_all(
            MetricValue(
                id=uuid.uuid4(),
                metric_definition_id=metric_a.id,
                scan_config_id=None,
                bucket=base - timedelta(hours=age),
                value=20.0,
            )
            for age in range(1, 60)
        )
        session.add_all(
            [
                AlertRuleState(
                    rule_id=rule.id,
                    scan_config_id=None,
                    scope_type=MetricScopeType.metric.value,
                    scope_ref=str(metric_b.id),
                    is_active=True,
                    opened_at=base,
                    last_anomaly_bucket=base,
                ),
                AlertRuleState(
                    rule_id=rule.id,
                    scan_config_id=None,
                    scope_type=MetricScopeType.lifecycle.value,
                    scope_ref=f"sunset_overdue:{uuid.uuid4()}",
                    is_active=True,
                    opened_at=base,
                    last_anomaly_bucket=base,
                ),
            ]
        )
        session.commit()
        metric_a_id, metric_b_id = metric_a.id, metric_b.id

    _set_adapter_values(
        sync_session_factory,
        monkeypatch,
        "fact batch",
        fact_sql,
        [(base, 20.0), (base + timedelta(hours=1), 20.0)],
        window=(base, base + timedelta(hours=2)),
    )
    metric_collect.collect_fact_metrics_batch.run([str(metric_a_id)])

    with sync_session_factory() as session:
        states = {
            (state.scope_type, state.scope_ref): state
            for state in session.scalars(select(AlertRuleState)).all()
        }
        assert states[(MetricScopeType.metric.value, str(metric_b_id))].is_active is True
        lifecycle_states = [
            state for (scope_type, _), state in states.items() if scope_type == "lifecycle"
        ]
        assert len(lifecycle_states) == 1
        assert lifecycle_states[0].is_active is True


def test_failed_scoring_keeps_metric_state_open_while_sibling_alerts(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A metric whose scoring fails keeps its open state; its sibling still alerts."""
    base = _recent_anchor()
    b0 = base.replace(tzinfo=None)
    b1 = (base + timedelta(hours=1)).replace(tzinfo=None)
    fact_sql = "SELECT ts, amount, user_id, country FROM revenue"
    with sync_session_factory() as session:
        project, source = _seed_project_and_ds(session)
        table = _seed_fact_table(session, project, source, sql=fact_sql)
        failing = _make_single_metric(
            session, project, table, aggregation=MetricAggregation.count, config={}
        )
        sibling = _make_single_metric(
            session,
            project,
            table,
            aggregation=MetricAggregation.sum,
            config={"measure_column": "amount"},
        )
        session.add(
            ProjectAnomalySettings(
                project_id=project.id,
                anomaly_detection_enabled=True,
                detect_metrics=True,
                sigma_threshold=3.0,
                min_expected_count=10,
            )
        )
        rule = _add_alert_rule(session, project.id)
        session.add(
            AlertRuleState(
                rule_id=rule.id,
                scan_config_id=None,
                scope_type=MetricScopeType.metric.value,
                scope_ref=str(failing.id),
                is_active=True,
                opened_at=base,
                last_anomaly_bucket=base,
            )
        )
        for metric in (failing, sibling):
            session.add_all(
                MetricValue(
                    id=uuid.uuid4(),
                    metric_definition_id=metric.id,
                    scan_config_id=None,
                    bucket=base - timedelta(hours=age),
                    value=20.0,
                )
                for age in range(1, 60)
            )
        session.commit()
        failing_id, sibling_id = failing.id, sibling.id

    adapter = _BatchAdapter(
        spec_values={
            (fact_sql, MetricAggregation.count, None, None): {b0: 20.0, b1: 20.0},
            (fact_sql, MetricAggregation.sum, "amount", None): {b0: 20.0, b1: 400.0},
        }
    )
    _patch(
        monkeypatch,
        sync_session_factory,
        adapter,
        window=(base, base + timedelta(hours=2)),
    )

    real_recalc = metrics_detect.recalculate_collected_metric_anomalies

    def _fail_one(session: Session, metric_definition_id: uuid.UUID, *, now: datetime) -> int:
        if metric_definition_id == failing_id:
            _fail_a_flush(session)
        return real_recalc(session, metric_definition_id, now=now)

    monkeypatch.setattr(metric_collect, "recalculate_collected_metric_anomalies", _fail_one)

    metric_collect.collect_fact_metrics_batch.run([str(failing_id), str(sibling_id)])

    with sync_session_factory() as session:
        states = {state.scope_ref: state for state in session.scalars(select(AlertRuleState)).all()}
        assert states[str(failing_id)].is_active is True
        assert states[str(sibling_id)].is_active is True
        [delivery] = session.scalars(select(AlertDelivery)).all()
        assert delivery.scan_config_id is None
        [item] = session.scalars(select(AlertDeliveryItem)).all()
        assert item.scope_ref == str(sibling_id)


def test_fact_batch_over_two_projects_creates_one_delivery_each(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A batch spanning two projects dispatches one NULL-scan delivery per project."""
    base = _recent_anchor()
    b0 = base.replace(tzinfo=None)
    b1 = (base + timedelta(hours=1)).replace(tzinfo=None)
    sql_a = "SELECT ts, amount, user_id, country FROM orders_a"
    sql_b = "SELECT ts, amount, user_id, country FROM orders_b"
    with sync_session_factory() as session:
        proj_a, source = _seed_project_and_ds(session)
        proj_b = Project(
            id=uuid.uuid4(),
            name="Project B",
            slug=f"proj-b-{uuid.uuid4().hex[:8]}",
            description="",
        )
        session.add(proj_b)
        session.flush()
        table_a = _seed_fact_table(session, proj_a, source, sql=sql_a)
        table_b = _seed_fact_table(session, proj_b, source, sql=sql_b)
        metric_a = _make_single_metric(
            session, proj_a, table_a, aggregation=MetricAggregation.count, config={}
        )
        metric_b = _make_single_metric(
            session, proj_b, table_b, aggregation=MetricAggregation.count, config={}
        )
        for proj, metric in ((proj_a, metric_a), (proj_b, metric_b)):
            session.add(
                ProjectAnomalySettings(
                    project_id=proj.id,
                    anomaly_detection_enabled=True,
                    detect_metrics=True,
                    sigma_threshold=3.0,
                    min_expected_count=10,
                )
            )
            _add_alert_rule(session, proj.id)
            session.add_all(
                MetricValue(
                    id=uuid.uuid4(),
                    metric_definition_id=metric.id,
                    scan_config_id=None,
                    bucket=base - timedelta(hours=age),
                    value=20.0,
                )
                for age in range(1, 60)
            )
        session.commit()
        ids = (proj_a.id, proj_b.id, metric_a.id, metric_b.id)

    adapter = _BatchAdapter(
        spec_values={
            (sql_a, MetricAggregation.count, None, None): {b0: 20.0, b1: 400.0},
            (sql_b, MetricAggregation.count, None, None): {b0: 20.0, b1: 400.0},
        }
    )
    _patch(monkeypatch, sync_session_factory, adapter, window=(base, base + timedelta(hours=2)))

    metric_collect.collect_fact_metrics_batch.run([str(ids[2]), str(ids[3])])

    with sync_session_factory() as session:
        deliveries = session.scalars(select(AlertDelivery)).all()
        assert {delivery.project_id for delivery in deliveries} == {ids[0], ids[1]}
        assert len(deliveries) == 2
        assert all(delivery.scan_config_id is None for delivery in deliveries)
        jobs = session.scalars(
            select(WorkerJob).where(WorkerJob.task_name == SEND_ALERT_DELIVERY.name)
        ).all()
        assert len(jobs) == 2


def test_two_spiked_metrics_on_one_rule_share_one_delivery_with_two_items(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two spiked fact metrics in one project batch share one delivery with two items."""
    base = _recent_anchor()
    b0 = base.replace(tzinfo=None)
    b1 = (base + timedelta(hours=1)).replace(tzinfo=None)
    fact_sql = "SELECT ts, amount, user_id, country FROM revenue"
    with sync_session_factory() as session:
        project, source = _seed_project_and_ds(session)
        table = _seed_fact_table(session, project, source, sql=fact_sql)
        m1 = _make_single_metric(
            session, project, table, aggregation=MetricAggregation.count, config={}
        )
        m2 = _make_single_metric(
            session,
            project,
            table,
            aggregation=MetricAggregation.sum,
            config={"measure_column": "amount"},
        )
        session.add(
            ProjectAnomalySettings(
                project_id=project.id,
                anomaly_detection_enabled=True,
                detect_metrics=True,
                sigma_threshold=3.0,
                min_expected_count=10,
            )
        )
        _add_alert_rule(session, project.id)
        for metric in (m1, m2):
            session.add_all(
                MetricValue(
                    id=uuid.uuid4(),
                    metric_definition_id=metric.id,
                    scan_config_id=None,
                    bucket=base - timedelta(hours=age),
                    value=20.0,
                )
                for age in range(1, 60)
            )
        session.commit()
        m1_id, m2_id = m1.id, m2.id

    adapter = _BatchAdapter(
        spec_values={
            (fact_sql, MetricAggregation.count, None, None): {b0: 20.0, b1: 400.0},
            (fact_sql, MetricAggregation.sum, "amount", None): {b0: 20.0, b1: 400.0},
        }
    )
    _patch(monkeypatch, sync_session_factory, adapter, window=(base, base + timedelta(hours=2)))

    metric_collect.collect_fact_metrics_batch.run([str(m1_id), str(m2_id)])

    with sync_session_factory() as session:
        [delivery] = session.scalars(select(AlertDelivery)).all()
        assert delivery.scan_config_id is None
        assert delivery.matched_count == 2
        items = session.scalars(select(AlertDeliveryItem)).all()
        assert {item.scope_ref for item in items} == {str(m1_id), str(m2_id)}


def test_soft_time_limit_in_second_project_preserves_first_projects_delivery(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SoftTimeLimitExceeded in project B keeps project A's committed delivery."""
    base = _recent_anchor()
    b0 = base.replace(tzinfo=None)
    b1 = (base + timedelta(hours=1)).replace(tzinfo=None)
    sql_a = "SELECT ts, amount, user_id, country FROM orders_a"
    sql_b = "SELECT ts, amount, user_id, country FROM orders_b"
    # Pin UUID ordering so project A is always processed before project B.
    proj_a_id = uuid.UUID("00000000-0000-4000-8000-000000000001")
    proj_b_id = uuid.UUID("00000000-0000-4000-8000-000000000002")
    with sync_session_factory() as session:
        _, source = _seed_project_and_ds(session)
        proj_a = Project(id=proj_a_id, name="A", slug=f"a-{uuid.uuid4().hex[:6]}", description="")
        proj_b = Project(id=proj_b_id, name="B", slug=f"b-{uuid.uuid4().hex[:6]}", description="")
        session.add_all([proj_a, proj_b])
        session.flush()
        table_a = _seed_fact_table(session, proj_a, source, sql=sql_a)
        table_b = _seed_fact_table(session, proj_b, source, sql=sql_b)
        metric_a = _make_single_metric(
            session, proj_a, table_a, aggregation=MetricAggregation.count, config={}
        )
        metric_b = _make_single_metric(
            session, proj_b, table_b, aggregation=MetricAggregation.count, config={}
        )
        for proj, metric in ((proj_a, metric_a), (proj_b, metric_b)):
            session.add(
                ProjectAnomalySettings(
                    project_id=proj.id,
                    anomaly_detection_enabled=True,
                    detect_metrics=True,
                    sigma_threshold=3.0,
                    min_expected_count=10,
                )
            )
            _add_alert_rule(session, proj.id)
            session.add_all(
                MetricValue(
                    id=uuid.uuid4(),
                    metric_definition_id=metric.id,
                    scan_config_id=None,
                    bucket=base - timedelta(hours=age),
                    value=20.0,
                )
                for age in range(1, 60)
            )
        session.commit()
        metric_a_id, metric_b_id = metric_a.id, metric_b.id

    adapter = _BatchAdapter(
        spec_values={
            (sql_a, MetricAggregation.count, None, None): {b0: 20.0, b1: 400.0},
            (sql_b, MetricAggregation.count, None, None): {b0: 20.0, b1: 400.0},
        }
    )
    _patch(monkeypatch, sync_session_factory, adapter, window=(base, base + timedelta(hours=2)))

    real_recalc = metrics_detect.recalculate_collected_metric_anomalies

    def _timeout_project_b(
        session: Session, metric_definition_id: uuid.UUID, *, now: datetime
    ) -> int:
        if metric_definition_id == metric_b_id:
            raise SoftTimeLimitExceeded()
        return real_recalc(session, metric_definition_id, now=now)

    monkeypatch.setattr(
        metric_collect, "recalculate_collected_metric_anomalies", _timeout_project_b
    )

    with pytest.raises(SoftTimeLimitExceeded):
        metric_collect.collect_fact_metrics_batch.run([str(metric_a_id), str(metric_b_id)])

    with sync_session_factory() as session:
        [delivery] = session.scalars(select(AlertDelivery)).all()
        assert delivery.project_id == proj_a_id
        assert delivery.scan_config_id is None
        [job] = session.scalars(
            select(WorkerJob).where(WorkerJob.task_name == SEND_ALERT_DELIVERY.name)
        ).all()
        assert job.args_json == [str(delivery.id)]


def test_scan_run_preserves_open_fact_incident_and_closes_archived_metric(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A scan pass neither closes nor sends a live fact metric, but closes archived ones."""
    base = _recent_anchor()
    with sync_session_factory() as session:
        project, source = _seed_project_and_ds(session)
        config = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=source.id,
            project_id=project.id,
            name="Hourly Scan",
            base_query="SELECT time, event_name FROM events",
            time_column="time",
            cardinality_threshold=100,
            interval="1h",
        )
        session.add(config)
        table = _seed_fact_table(session, project, source)
        live_fact = _make_single_metric(
            session, project, table, aggregation=MetricAggregation.count, config={}
        )
        archived_fact = _make_single_metric(
            session,
            project,
            table,
            aggregation=MetricAggregation.sum,
            config={"measure_column": "amount"},
        )
        archived_fact.status = MetricStatus.archived
        rule = _add_alert_rule(session, project.id)
        session.add_all(
            [
                MetricValue(
                    id=uuid.uuid4(),
                    metric_definition_id=live_fact.id,
                    scan_config_id=None,
                    bucket=base,
                    value=400.0,
                ),
                MetricAnomaly(
                    id=uuid.uuid4(),
                    scan_config_id=None,
                    scope_type=MetricScopeType.metric.value,
                    scope_ref=str(live_fact.id),
                    bucket=base,
                    direction="spike",
                    actual_count=400.0,
                    expected_count=20.0,
                    stddev=1.0,
                    z_score=10.0,
                ),
                AlertRuleState(
                    rule_id=rule.id,
                    scan_config_id=None,
                    scope_type=MetricScopeType.metric.value,
                    scope_ref=str(live_fact.id),
                    is_active=True,
                    opened_at=base,
                    last_anomaly_bucket=base,
                    last_notified_at=None,
                ),
                AlertRuleState(
                    rule_id=rule.id,
                    scan_config_id=None,
                    scope_type=MetricScopeType.metric.value,
                    scope_ref=str(archived_fact.id),
                    is_active=True,
                    opened_at=base,
                    last_anomaly_bucket=base,
                ),
            ]
        )
        session.commit()

        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.commit()

        assert delivery_ids == []
        states = {state.scope_ref: state for state in session.scalars(select(AlertRuleState)).all()}
        assert states[str(live_fact.id)].is_active is True
        assert states[str(archived_fact.id)].is_active is False
        assert states[str(archived_fact.id)].closed_at is not None


def test_event_composition_alerts_through_scan_not_its_own_collection(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Event_composition collection sends nothing; the scan pass dispatches under scan."""
    base = _recent_anchor()
    with sync_session_factory() as session:
        project, source = _seed_project_and_ds(session)
        config = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=source.id,
            project_id=project.id,
            name="Hourly Scan",
            base_query="SELECT time, event_name FROM events",
            time_column="time",
            cardinality_threshold=100,
            interval="1h",
        )
        event_type = EventType(
            id=uuid.uuid4(),
            project_id=project.id,
            name="page",
            display_name="Page",
            description="",
        )
        session.add_all([config, event_type])
        session.flush()
        event = Event(
            id=uuid.uuid4(),
            project_id=project.id,
            event_type_id=event_type.id,
            name="signup",
            description="",
            status="implemented",
        )
        session.add(event)
        session.flush()
        for age in range(60):
            session.add(
                EventMetric(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_id=event.id,
                    event_type_id=None,
                    bucket=base - timedelta(hours=age),
                    count=400 if age == 0 else 20,
                )
            )
        comp = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name="signup_comp",
            display_name="Signups",
            kind=MetricKind.event_composition,
            composition=MetricComposition.single,
            numerator_event_id=event.id,
            config={},
            interval=None,
            status=MetricStatus.active,
            anomaly_detection_enabled=True,
        )
        session.add(comp)
        session.add(
            ProjectAnomalySettings(
                project_id=project.id,
                anomaly_detection_enabled=True,
                detect_metrics=True,
                sigma_threshold=3.0,
                min_expected_count=10,
            )
        )
        _add_alert_rule(session, project.id)
        session.commit()
        comp_id, config_id = comp.id, config.id

    _patch(monkeypatch, sync_session_factory, _BatchAdapter(spec_values={}))

    # Own collection composes values, but neither scores nor dispatches alerts.
    metric_collect.collect_metric_definitions.run(str(comp_id))
    with sync_session_factory() as session:
        assert session.scalars(select(MetricValue)).all()
        assert session.scalars(select(MetricAnomaly)).all() == []
        assert session.scalars(select(AlertDelivery)).all() == []

        # Scan scoring + scan dispatch sends the event_composition alert under the scan.
        config = session.get_one(ScanConfig, config_id)
        metrics_detect._recalculate_metric_anomalies(
            session,
            config,
            evaluation_start=base - timedelta(hours=2),
            evaluation_end=base + timedelta(hours=1),
        )
        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.commit()

        assert len(delivery_ids) == 1
        [delivery] = session.scalars(select(AlertDelivery)).all()
        assert delivery.scan_config_id == config_id
        [item] = session.scalars(select(AlertDeliveryItem)).all()
        assert item.scope_ref == str(comp_id)


@pytest.mark.parametrize("kind", _KINDS)
def test_dispatch_failure_still_commits_anomalies_and_succeeds(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    """A failure in alert dispatch still commits scores and leaves collection success."""
    _project_id, metric_id, _rule_id, base, _sql = _seed_recent_alertable(
        sync_session_factory, monkeypatch, kind
    )

    real_prepare = metrics_dispatch.prepare_metric_deliveries

    def _boom(
        session: Session,
        project_id: uuid.UUID,
        metric_ids: list[uuid.UUID],
        *,
        scored_at: datetime,
    ) -> list[uuid.UUID]:
        # The half-done work must go with the savepoint, not only the failed row.
        assert real_prepare(session, project_id, metric_ids, scored_at=scored_at)
        _fail_a_flush(session)
        return []

    monkeypatch.setattr(metric_collect, "prepare_metric_deliveries", _boom)

    _collect(kind, metric_id)

    with sync_session_factory() as session:
        metric = session.get_one(MetricDefinition, metric_id)
        assert (metric.last_collection_status, metric.last_collection_error) == ("success", None)
        [anomaly] = session.scalars(select(MetricAnomaly)).all()
        assert anomaly.bucket == base + timedelta(hours=1)
        assert session.scalars(select(AlertDelivery)).all() == []
        assert session.scalars(select(AlertRuleState)).all() == []


def test_settling_due_rule_matches_collection_schedule(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Scheduler due rule and API _collection_schedule agree on settling re-collection."""
    settling = timedelta(minutes=120)
    day = datetime(2026, 7, 18, 0, 0, tzinfo=UTC)
    with sync_session_factory() as session:
        project, source = _seed_project_and_ds(session)
        session.add(
            ProjectAnomalySettings(
                project_id=project.id,
                anomaly_detection_enabled=True,
                anomaly_ingestion_settling_minutes=120,
            )
        )
        daily = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name="daily-monitored",
            display_name="Daily",
            kind=MetricKind.sql,
            config={},
            data_source_id=source.id,
            interval=ScanInterval.d1,
            status=MetricStatus.active,
            anomaly_detection_enabled=True,
            last_collection_window_to=day,
            last_collected_at=day + timedelta(minutes=5),
        )
        hourly = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name="hourly-monitored",
            display_name="Hourly",
            kind=MetricKind.sql,
            config={},
            data_source_id=source.id,
            interval=ScanInterval.h1,
            status=MetricStatus.active,
            anomaly_detection_enabled=True,
            last_collection_window_to=day + timedelta(hours=10),
            last_collected_at=day + timedelta(hours=10, minutes=5),
        )
        unmonitored = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name="daily-unmonitored",
            display_name="Daily Unmonitored",
            kind=MetricKind.sql,
            config={},
            data_source_id=source.id,
            interval=ScanInterval.d1,
            status=MetricStatus.active,
            anomaly_detection_enabled=False,
            last_collection_window_to=day,
            last_collected_at=day + timedelta(minutes=5),
        )
        session.add_all([daily, hourly, unmonitored])
        session.commit()

        def _due(metric: MetricDefinition, now: datetime) -> bool:
            return metrics_schedule._metric_definition_due(
                session, metric, now=now, settling_delay=settling
            )

        # Daily collected at 00:05: not due at 01:00 (next is 02:00), due at 02:05.
        at_0100 = day + timedelta(hours=1)
        assert _due(daily, at_0100) is False
        assert metric_definition_service._collection_schedule(
            daily, None, now=at_0100, settling_delay=settling
        ) == (day + timedelta(hours=2), False)

        at_0205 = day + timedelta(hours=2, minutes=5)
        assert _due(daily, at_0205) is True
        assert metric_definition_service._collection_schedule(
            daily, None, now=at_0205, settling_delay=settling
        ) == (at_0205, True)

        # After the 02:05 run, not due at 02:10 (next is tomorrow's 00:00 boundary).
        daily.last_collected_at = at_0205
        at_0210 = day + timedelta(hours=2, minutes=10)
        assert _due(daily, at_0210) is False
        assert metric_definition_service._collection_schedule(
            daily, None, now=at_0210, settling_delay=settling
        ) == (day + timedelta(days=1), False)

        # Hourly at 120m settling gets no extra run before the next hour boundary.
        at_1030 = day + timedelta(hours=10, minutes=30)
        assert _due(hourly, at_1030) is False
        assert metric_definition_service._collection_schedule(
            hourly, None, now=at_1030, settling_delay=settling
        ) == (day + timedelta(hours=11), False)

        # Unmonitored daily gets no settling re-collection at 02:05.
        assert _due(unmonitored, at_0205) is False
        assert metric_definition_service._collection_schedule(
            unmonitored, None, now=at_0205, settling_delay=settling
        ) == (day + timedelta(days=1), False)


@pytest.mark.parametrize("scored", [None, "detection", "metrics", "on"])
def test_only_a_project_that_scores_metrics_gets_the_settled_collection(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, scored: str | None
) -> None:
    """One settings read per tick decides it; a switched-off project gets no extra query."""
    # Settling 0 puts the settled instant on the day boundary, so a collection
    # stamped before it is due at any time of day.
    day = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    with sync_session_factory() as session:
        project, source = _seed_project_and_ds(session)
        if scored is not None:
            session.add(
                ProjectAnomalySettings(
                    project_id=project.id,
                    anomaly_detection_enabled=scored != "detection",
                    detect_metrics=scored != "metrics",
                    anomaly_ingestion_settling_minutes=0,
                )
            )
        session.add_all(
            MetricDefinition(
                id=uuid.uuid4(),
                project_id=project.id,
                name=f"daily-{number}",
                display_name="Daily",
                kind=MetricKind.sql,
                config={},
                data_source_id=source.id,
                interval=ScanInterval.d1,
                status=MetricStatus.active,
                last_collection_window_to=day,
                last_collected_at=day - timedelta(minutes=5),
            )
            for number in range(3)
        )
        session.commit()
        engine = session.get_bind()

    monkeypatch.setattr(metrics_schedule, "_get_sync_session", sync_session_factory)
    reads: list[str] = []

    def _record(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        if "project_anomaly_settings" in statement:
            reads.append(statement)

    event.listen(engine, "before_cursor_execute", _record)
    try:
        result = metrics_schedule.check_metric_definitions_due.run()
    finally:
        event.remove(engine, "before_cursor_execute", _record)

    assert result == {"checked": 3, "dispatched": 3 if scored == "on" else 0}
    assert len(reads) == 1


def test_the_settled_collection_closes_a_recovered_daily_metric(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The run that scores the newest day as normal also ends the previous day's incident."""
    now = datetime.now(UTC)
    # The newest daily bucket settled minutes ago, whatever the time of day.
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    settling = max(0, int((now - day).total_seconds() // 60) - 5)
    with sync_session_factory() as session:
        project, source = _seed_project_and_ds(session)
        session.add(
            ProjectAnomalySettings(
                project_id=project.id,
                anomaly_detection_enabled=True,
                sigma_threshold=3.0,
                min_expected_count=10,
                anomaly_ingestion_settling_minutes=settling,
            )
        )
        metric = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name="daily",
            display_name="Daily",
            kind=MetricKind.sql,
            config={},
            data_source_id=source.id,
            interval=ScanInterval.d1,
            status=MetricStatus.active,
            last_collection_window_to=day,
            last_collected_at=now,
        )
        session.add(metric)
        rule = _add_alert_rule(session, project.id)
        session.add(
            AlertRuleState(
                rule_id=rule.id,
                scan_config_id=None,
                scope_type=MetricScopeType.metric.value,
                scope_ref=str(metric.id),
                is_active=True,
                opened_at=day,
                last_anomaly_bucket=day - timedelta(days=2),
            )
        )
        session.flush()
        session.add_all(
            MetricValue(
                metric_definition_id=metric.id,
                bucket=day - timedelta(days=age),
                value=400.0 if age == 2 else 20.0,
            )
            for age in range(1, 60)
        )
        session.commit()

        metric_collect._score_and_alert(session, project.id, [metric.id], dispatch_alerts=True)

        [anomaly] = session.scalars(select(MetricAnomaly)).all()
        assert anomaly.bucket == day - timedelta(days=2)
        [state] = session.scalars(select(AlertRuleState)).all()
        assert state.is_active is False
        assert session.scalars(select(AlertDelivery)).all() == []


@pytest.mark.parametrize("kind", _KINDS)
def test_a_demo_build_scores_metrics_without_alerting(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    """The demo build stores the anomaly of a spiked metric and sends nothing."""
    _project_id, metric_id, _rule_id, base, _sql = _seed_recent_alertable(
        sync_session_factory, monkeypatch, kind
    )
    window = (base, base + timedelta(hours=2))

    with sync_session_factory() as session:
        demo_pipeline._collect_metrics(session, [metric_id], kinds=None, window=window)

    with sync_session_factory() as session:
        [anomaly] = session.scalars(select(MetricAnomaly)).all()
        assert anomaly.bucket == base + timedelta(hours=1)
        assert session.scalars(select(AlertDelivery)).all() == []
        assert (
            session.scalars(
                select(WorkerJob).where(WorkerJob.task_name == SEND_ALERT_DELIVERY.name)
            ).all()
            == []
        )


# ── Closing incidents on metric/scan lifecycle changes ───────────────────────


def _seed_pagerduty_incident(
    session: object,
    *,
    project_id: uuid.UUID,
    destination_id: uuid.UUID,
    rule_id: uuid.UUID,
    scope_type: str,
    scope_ref: str,
    bucket: datetime,
) -> tuple[AlertRuleState, uuid.UUID]:
    """Seed one open project-global state and a matching PagerDuty delivery item."""
    group_id = rule_state_closing.correlation_group_id(
        scan_config_id=None,
        rule_id=rule_id,
        scope_type=scope_type,
        scope_ref=scope_ref,
        direction=AnomalyDirection.spike.value,
    )
    state = AlertRuleState(
        id=uuid.uuid4(),
        rule_id=rule_id,
        scan_config_id=None,
        scope_type=scope_type,
        scope_ref=scope_ref,
        is_active=True,
        opened_at=bucket,
        last_anomaly_bucket=bucket,
    )
    delivery = AlertDelivery(
        id=uuid.uuid4(),
        project_id=project_id,
        scan_config_id=None,
        destination_id=destination_id,
        rule_id=rule_id,
        status=AlertDeliveryStatus.sent.value,
        channel="pagerduty",
        matched_count=1,
        payload_snapshot={"scan_name": None, "items": []},
    )
    item = AlertDeliveryItem(
        id=uuid.uuid4(),
        delivery_id=delivery.id,
        scope_type=scope_type,
        scope_ref=scope_ref,
        scope_name="Tracked scope",
        bucket=bucket,
        direction=AnomalyDirection.spike.value,
        actual_count=400.0,
        expected_count=20.0,
        absolute_delta=380.0,
        percent_delta=1900.0,
        correlation_group_id=group_id,
    )
    session.add_all([state, delivery, item])  # type: ignore[attr-defined]
    return state, group_id


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [MetricKind.fact, MetricKind.sql])
@pytest.mark.parametrize(
    "action", ["archive", "unmonitor", "delete", "bulk_archive", "bulk_unmonitor"]
)
async def test_archiving_unmonitoring_or_deleting_metric_closes_state_and_resolves_pagerduty(
    kind: MetricKind,
    action: str,
) -> None:
    """In a scan-less project, archiving/unmonitoring/deleting closes states and resolves PD."""
    bucket = _recent_anchor()
    slug = f"close-metric-{uuid.uuid4().hex[:8]}"
    async with TestSessionLocal() as session:
        project = Project(id=uuid.uuid4(), name="No Scan", slug=slug, description="")
        session.add(project)
        await session.flush()

        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=project.id,
            type="pagerduty",
            name="PD",
            enabled=True,
            pagerduty_routing_key_encrypted="secret",
        )
        rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            name="PD Metrics",
            enabled=True,
            include_metrics=True,
            notify_on_spike=True,
            notify_on_drop=True,
            min_percent_delta=0,
            min_absolute_delta=0,
            min_expected_count=0,
            cooldown_minutes=60,
        )
        session.add_all([destination, rule])
        await session.flush()

        target = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name=f"target-{uuid.uuid4().hex[:6]}",
            display_name="Target",
            kind=kind,
            config={},
            interval=ScanInterval.h1,
            status=MetricStatus.active,
            anomaly_detection_enabled=True,
        )
        sibling = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name=f"sibling-{uuid.uuid4().hex[:6]}",
            display_name="Sibling",
            kind=kind,
            config={},
            interval=ScanInterval.h1,
            status=MetricStatus.active,
            anomaly_detection_enabled=True,
        )
        session.add_all([target, sibling])
        await session.flush()

        if action == "delete":
            # Inclusive filter that will empty on delete, disabling the rule:
            # PagerDuty resolve must still be queued before clear_rule_states runs.
            session.add(
                AlertRuleFilter(
                    id=uuid.uuid4(),
                    rule_id=rule.id,
                    field="metric",
                    operator="in",
                    values=[str(target.id)],
                    position=0,
                )
            )

        target_state, target_group = _seed_pagerduty_incident(
            session,
            project_id=project.id,
            destination_id=destination.id,
            rule_id=rule.id,
            scope_type=MetricScopeType.metric.value,
            scope_ref=str(target.id),
            bucket=bucket,
        )
        target_state.last_notified_at = datetime.now(UTC)
        sibling_state, sibling_group = _seed_pagerduty_incident(
            session,
            project_id=project.id,
            destination_id=destination.id,
            rule_id=rule.id,
            scope_type=MetricScopeType.metric.value,
            scope_ref=str(sibling.id),
            bucket=bucket,
        )
        await session.commit()
        project_id, target_id = project.id, target.id
        target_state_id, sibling_state_id = target_state.id, sibling_state.id

    async with TestSessionLocal() as session:
        if action == "archive":
            await metric_definition_service.update_metric_definition(
                session, slug, target_id, MetricDefinitionUpdate(status=MetricStatus.archived)
            )
        elif action == "unmonitor":
            await metric_definition_service.update_metric_definition(
                session, slug, target_id, MetricDefinitionUpdate(anomaly_detection_enabled=False)
            )
        elif action == "delete":
            await metric_definition_service.delete_metric_definition(session, slug, target_id)
        elif action == "bulk_archive":
            await metric_definition_service.bulk_update_metric_definitions(
                session,
                slug,
                MetricDefinitionBulkUpdate(metric_ids=[target_id], status=MetricStatus.archived),
            )
        else:
            await metric_definition_service.bulk_update_metric_definitions(
                session,
                slug,
                MetricDefinitionBulkUpdate(metric_ids=[target_id], anomaly_detection_enabled=False),
            )

    async with TestSessionLocal() as session:
        jobs = (
            await session.scalars(
                select(WorkerJob).where(WorkerJob.task_name == RESOLVE_PAGERDUTY_INCIDENTS.name)
            )
        ).all()
        assert len(jobs) == 1
        assert jobs[0].args_json[0] == str(project_id)
        assert str(target_group) in jobs[0].args_json[1]
        assert str(sibling_group) not in jobs[0].args_json[1]

        if action != "delete":
            stored_target = await session.get(AlertRuleState, target_state_id)
            assert stored_target is not None
            assert stored_target.is_active is False
            assert stored_target.closed_at is not None
            assert stored_target.last_notified_at is None

            stored_sibling = await session.get(AlertRuleState, sibling_state_id)
            assert stored_sibling is not None
            assert stored_sibling.is_active is True


@pytest.mark.asyncio
async def test_scan_run_after_metric_close_does_not_close_or_resolve_again() -> None:
    """A scan run after archiving a metric must not close or resolve it a second time."""
    bucket = _recent_anchor()
    slug = f"close-once-{uuid.uuid4().hex[:8]}"
    async with TestSessionLocal() as session:
        project = Project(id=uuid.uuid4(), name="With Scan", slug=slug, description="")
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
        config = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=source.id,
            project_id=project.id,
            name="Hourly Scan",
            base_query="SELECT time, event_name FROM events",
            time_column="time",
            cardinality_threshold=100,
            interval="1h",
        )
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=project.id,
            type="pagerduty",
            name="PD",
            enabled=True,
            pagerduty_routing_key_encrypted="secret",
        )
        rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            name="PD Metrics",
            enabled=True,
            include_metrics=True,
            notify_on_spike=True,
            notify_on_drop=True,
            min_percent_delta=0,
            min_absolute_delta=0,
            min_expected_count=0,
            cooldown_minutes=60,
        )
        metric = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name=f"fact-{uuid.uuid4().hex[:6]}",
            display_name="Revenue",
            kind=MetricKind.fact,
            config={},
            interval=ScanInterval.h1,
            status=MetricStatus.active,
            anomaly_detection_enabled=True,
        )
        session.add_all([config, destination, rule, metric])
        await session.flush()
        state, _group_id = _seed_pagerduty_incident(
            session,
            project_id=project.id,
            destination_id=destination.id,
            rule_id=rule.id,
            scope_type=MetricScopeType.metric.value,
            scope_ref=str(metric.id),
            bucket=bucket,
        )
        await session.commit()
        metric_id, config_id, state_id = metric.id, config.id, state.id

    async with TestSessionLocal() as session:
        await metric_definition_service.update_metric_definition(
            session, slug, metric_id, MetricDefinitionUpdate(status=MetricStatus.archived)
        )

    async with TestSessionLocal() as session:
        stored = await session.get(AlertRuleState, state_id)
        assert stored is not None
        assert stored.is_active is False
        first_closed_at = stored.closed_at
        assert first_closed_at is not None

        def _run_scan_dispatch(sync_sess: Session) -> list[uuid.UUID]:
            scan = sync_sess.get_one(ScanConfig, config_id)
            return metrics_dispatch._prepare_alert_deliveries(sync_sess, scan, scan_job_id=None)

        delivery_ids = await session.run_sync(_run_scan_dispatch)
        await session.commit()

        assert delivery_ids == []
        await session.refresh(stored)
        assert stored.is_active is False
        assert stored.closed_at == first_closed_at
        jobs = (
            await session.scalars(
                select(WorkerJob).where(WorkerJob.task_name == RESOLVE_PAGERDUTY_INCIDENTS.name)
            )
        ).all()
        assert len(jobs) == 1


@pytest.mark.parametrize("closed_by_user", [True, False])
def test_only_a_user_made_close_ends_the_cooldown(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    closed_by_user: bool,
) -> None:
    """A metric stopped and started again pages for an anomaly that is still there.

    Stopping it has resolved the PagerDuty incident, so the old cooldown would hide an
    incident tripl shows as firing. A recovery keeps the cooldown.
    """
    project_id, metric_id, _rule_id, _base, _sql = _seed_recent_alertable(
        sync_session_factory, monkeypatch, "sql", channel="pagerduty"
    )
    _collect("sql", metric_id)
    with sync_session_factory() as session:
        [delivery] = session.scalars(select(AlertDelivery)).all()
        delivery.status = AlertDeliveryStatus.sent.value
        [state] = session.scalars(select(AlertRuleState)).all()
        state.last_notified_at = datetime.now(UTC)
        session.flush()
        if closed_by_user:
            rule_state_closing._close_after_config_change(
                session, project_id, [AlertRuleState.scope_ref == str(metric_id)]
            )
        else:
            rule_state_closing.close_rule_states(
                session,
                project_id=project_id,
                states=[state],
                config_id=None,
                now=datetime.now(UTC),
            )
        assert state.is_active is False
        session.commit()

    _collect("sql", metric_id)

    with sync_session_factory() as session:
        [state] = session.scalars(select(AlertRuleState)).all()
        assert state.is_active is True
        assert len(session.scalars(select(AlertDelivery)).all()) == (2 if closed_by_user else 1)


def test_failing_metric_collection_leaves_open_incident_untouched(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A metric that keeps failing to collect is not a recovery and stays open."""
    _project_id, metric_id, _rule_id, base, _sql = _seed_recent_alertable(
        sync_session_factory, monkeypatch, "sql", channel="pagerduty"
    )
    _collect("sql", metric_id)

    class _BrokenWarehouse(FakeWarehouse):
        def get_preview_rows(
            self, *args: object, **kwargs: object
        ) -> tuple[list[str], list[object]]:
            raise RuntimeError("warehouse offline")

    _patch(
        monkeypatch,
        sync_session_factory,
        _BrokenWarehouse(),  # type: ignore[arg-type]
        window=(base + timedelta(hours=1), base + timedelta(hours=3)),
    )
    with pytest.raises(RuntimeError, match="warehouse offline"):
        _collect("sql", metric_id)

    with sync_session_factory() as session:
        [state] = session.scalars(select(AlertRuleState)).all()
        assert state.is_active is True
        assert state.closed_at is None
        assert (
            session.scalars(
                select(WorkerJob).where(WorkerJob.task_name == RESOLVE_PAGERDUTY_INCIDENTS.name)
            ).all()
            == []
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("has_scan", [False, True])
async def test_turning_a_metric_into_a_composition_closes_its_state_only_without_a_scan(
    has_scan: bool,
) -> None:
    """A composition is dispatched by scan runs, so without a scan nothing else would close it."""
    bucket = _recent_anchor()
    slug = f"kind-change-{uuid.uuid4().hex[:8]}"
    async with TestSessionLocal() as session:
        project = Project(id=uuid.uuid4(), name="Kind Change", slug=slug, description="")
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
        event_type = EventType(project_id=project.id, name="page", display_name="Page")
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=project.id,
            type="pagerduty",
            name="PD",
            enabled=True,
            pagerduty_routing_key_encrypted="secret",
        )
        rule = AlertRule(
            id=uuid.uuid4(), destination_id=destination.id, name="PD", include_metrics=True
        )
        metric = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name="revenue",
            display_name="Revenue",
            kind=MetricKind.sql,
            config={"metric_sql": "SELECT ts, value FROM t", "time_column": "ts"},
            data_source_id=source.id,
            interval=ScanInterval.h1,
            status=MetricStatus.active,
            anomaly_detection_enabled=True,
        )
        session.add_all([event_type, destination, rule, metric])
        if has_scan:
            session.add(
                ScanConfig(
                    id=uuid.uuid4(),
                    data_source_id=source.id,
                    project_id=project.id,
                    name="Hourly Scan",
                    base_query="SELECT time, event_name FROM events",
                    time_column="time",
                    cardinality_threshold=100,
                    interval="1h",
                )
            )
        await session.flush()
        state, _group_id = _seed_pagerduty_incident(
            session,
            project_id=project.id,
            destination_id=destination.id,
            rule_id=rule.id,
            scope_type=MetricScopeType.metric.value,
            scope_ref=str(metric.id),
            bucket=bucket,
        )
        await session.commit()
        metric_id, state_id, event_type_id = metric.id, state.id, event_type.id

    async with TestSessionLocal() as session:
        await metric_definition_service.update_metric_definition(
            session,
            slug,
            metric_id,
            MetricDefinitionUpdate(
                definition=EventCompositionMetricDefinition(
                    composition=MetricComposition.single, numerator_event_type_id=event_type_id
                )
            ),
        )

    async with TestSessionLocal() as session:
        stored = await session.get(AlertRuleState, state_id)
        assert stored is not None
        assert stored.is_active is has_scan
        jobs = (
            await session.scalars(
                select(WorkerJob).where(WorkerJob.task_name == RESOLVE_PAGERDUTY_INCIDENTS.name)
            )
        ).all()
        assert len(jobs) == (0 if has_scan else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action", ["delete_scan", "clear_interval", "clear_time_column", "delete_data_source"]
)
async def test_removing_last_scheduled_scan_closes_composition_and_lifecycle_states(
    action: str,
) -> None:
    """Deleting or unscheduling the last scheduled scan closes composition & lifecycle states."""
    bucket = _recent_anchor()
    slug = f"last-scan-{uuid.uuid4().hex[:8]}"
    async with TestSessionLocal() as session:
        project = Project(id=uuid.uuid4(), name="Last Scan", slug=slug, description="")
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
        scheduled = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=source.id,
            project_id=project.id,
            name="Scheduled Scan",
            base_query="SELECT time, event_name FROM events",
            time_column="time",
            cardinality_threshold=100,
            interval="1h",
        )
        # An unscheduled scan must not count as a remaining scheduled scan.
        unscheduled = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=source.id,
            project_id=project.id,
            name="Manual Only Scan",
            base_query="SELECT event_name FROM events",
            time_column=None,
            cardinality_threshold=100,
            interval=None,
        )
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=project.id,
            type="pagerduty",
            name="PD",
            enabled=True,
            pagerduty_routing_key_encrypted="secret",
        )
        rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            name="PD All",
            enabled=True,
            include_metrics=True,
            include_lifecycle=True,
            notify_on_spike=True,
            notify_on_drop=True,
            min_percent_delta=0,
            min_absolute_delta=0,
            min_expected_count=0,
            cooldown_minutes=60,
        )
        comp_metric = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name=f"comp-{uuid.uuid4().hex[:6]}",
            display_name="Comp",
            kind=MetricKind.event_composition,
            composition=MetricComposition.single,
            config={},
            interval=None,
            status=MetricStatus.active,
            anomaly_detection_enabled=True,
        )
        fact_metric = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name=f"fact-{uuid.uuid4().hex[:6]}",
            display_name="Fact",
            kind=MetricKind.fact,
            config={},
            interval=ScanInterval.h1,
            status=MetricStatus.active,
            anomaly_detection_enabled=True,
        )
        session.add_all([scheduled, unscheduled, destination, rule, comp_metric, fact_metric])
        await session.flush()

        comp_state, comp_group = _seed_pagerduty_incident(
            session,
            project_id=project.id,
            destination_id=destination.id,
            rule_id=rule.id,
            scope_type=MetricScopeType.metric.value,
            scope_ref=str(comp_metric.id),
            bucket=bucket,
        )
        lifecycle_state, lifecycle_group = _seed_pagerduty_incident(
            session,
            project_id=project.id,
            destination_id=destination.id,
            rule_id=rule.id,
            scope_type=MetricScopeType.lifecycle.value,
            scope_ref=f"sunset_overdue:{uuid.uuid4().hex}",
            bucket=bucket,
        )
        fact_state, fact_group = _seed_pagerduty_incident(
            session,
            project_id=project.id,
            destination_id=destination.id,
            rule_id=rule.id,
            scope_type=MetricScopeType.metric.value,
            scope_ref=str(fact_metric.id),
            bucket=bucket,
        )
        await session.commit()
        scan_id, source_id = scheduled.id, source.id
        comp_state_id, lifecycle_state_id, fact_state_id = (
            comp_state.id,
            lifecycle_state.id,
            fact_state.id,
        )

    async with TestSessionLocal() as session:
        if action == "delete_scan":
            await scan_service.delete_scan_config(session, slug, scan_id)
        elif action == "clear_interval":
            await scan_service.update_scan_config(
                session, slug, scan_id, ScanConfigUpdate(interval=None)
            )
        elif action == "clear_time_column":
            await scan_service.update_scan_config(
                session, slug, scan_id, ScanConfigUpdate(time_column=None)
            )
        else:
            await datasource_service.delete_data_source(session, source_id)

    async with TestSessionLocal() as session:
        stored_comp = await session.get(AlertRuleState, comp_state_id)
        stored_life = await session.get(AlertRuleState, lifecycle_state_id)
        stored_fact = await session.get(AlertRuleState, fact_state_id)
        assert stored_comp is not None and stored_comp.is_active is False
        assert stored_comp.closed_at is not None
        assert stored_life is not None and stored_life.is_active is False
        assert stored_life.closed_at is not None
        # Monitored fact metric still collects on its own and stays open.
        assert stored_fact is not None and stored_fact.is_active is True

        jobs = (
            await session.scalars(
                select(WorkerJob).where(WorkerJob.task_name == RESOLVE_PAGERDUTY_INCIDENTS.name)
            )
        ).all()
        assert len(jobs) == 1
        resolved_groups = set(jobs[0].args_json[1])
        assert str(comp_group) in resolved_groups
        assert str(lifecycle_group) in resolved_groups
        assert str(fact_group) not in resolved_groups


@pytest.mark.asyncio
async def test_deleting_one_of_two_scheduled_scans_keeps_composition_and_lifecycle_open() -> None:
    """When another scheduled scan remains, composition and lifecycle states stay open."""
    bucket = _recent_anchor()
    slug = f"two-scans-{uuid.uuid4().hex[:8]}"
    async with TestSessionLocal() as session:
        project = Project(id=uuid.uuid4(), name="Two Scans", slug=slug, description="")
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
        first = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=source.id,
            project_id=project.id,
            name="Scan 1",
            base_query="SELECT time, event_name FROM events",
            time_column="time",
            cardinality_threshold=100,
            interval="1h",
        )
        second = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=source.id,
            project_id=project.id,
            name="Scan 2",
            base_query="SELECT time, event_name FROM events",
            time_column="time",
            cardinality_threshold=100,
            interval="1h",
        )
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=project.id,
            type="pagerduty",
            name="PD",
            enabled=True,
            pagerduty_routing_key_encrypted="secret",
        )
        rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            name="PD All",
            enabled=True,
            include_metrics=True,
            include_lifecycle=True,
            notify_on_spike=True,
            notify_on_drop=True,
            min_percent_delta=0,
            min_absolute_delta=0,
            min_expected_count=0,
            cooldown_minutes=60,
        )
        comp_metric = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name=f"comp-{uuid.uuid4().hex[:6]}",
            display_name="Comp",
            kind=MetricKind.event_composition,
            composition=MetricComposition.single,
            config={},
            interval=None,
            status=MetricStatus.active,
            anomaly_detection_enabled=True,
        )
        session.add_all([first, second, destination, rule, comp_metric])
        await session.flush()

        comp_state, _ = _seed_pagerduty_incident(
            session,
            project_id=project.id,
            destination_id=destination.id,
            rule_id=rule.id,
            scope_type=MetricScopeType.metric.value,
            scope_ref=str(comp_metric.id),
            bucket=bucket,
        )
        lifecycle_state, _ = _seed_pagerduty_incident(
            session,
            project_id=project.id,
            destination_id=destination.id,
            rule_id=rule.id,
            scope_type=MetricScopeType.lifecycle.value,
            scope_ref=f"sunset_overdue:{uuid.uuid4().hex}",
            bucket=bucket,
        )
        await session.commit()
        first_id, comp_state_id, lifecycle_state_id = first.id, comp_state.id, lifecycle_state.id

    async with TestSessionLocal() as session:
        await scan_service.delete_scan_config(session, slug, first_id)

    async with TestSessionLocal() as session:
        stored_comp = await session.get(AlertRuleState, comp_state_id)
        stored_life = await session.get(AlertRuleState, lifecycle_state_id)
        assert stored_comp is not None and stored_comp.is_active is True
        assert stored_life is not None and stored_life.is_active is True
        jobs = (
            await session.scalars(
                select(WorkerJob).where(WorkerJob.task_name == RESOLVE_PAGERDUTY_INCIDENTS.name)
            )
        ).all()
        assert jobs == []


# ── In-app metric signal notifications from collection ───────────────────────


def _add_metric_watcher(session: Session, project_id: uuid.UUID, metric_id: uuid.UUID) -> uuid.UUID:
    user = User(
        id=uuid.uuid4(),
        email=f"watcher-{uuid.uuid4().hex[:6]}@example.com",
        name="Watcher",
        password_hash="x",
    )
    session.add(user)
    session.flush()
    session.add(OrganizationMember(organization_id=DEFAULT_ORG_ID, user_id=user.id, role="member"))
    session.add(ProjectMember(project_id=project_id, user_id=user.id, role="editor"))
    session.add(
        Subscription(
            user_id=user.id,
            project_id=project_id,
            entity_type="metric",
            entity_id=metric_id,
            reasons=["manual"],
            muted=False,
        )
    )
    session.flush()
    return user.id


@pytest.mark.parametrize("kind", _KINDS)
def test_metric_collection_notifies_watchers_and_scan_does_not_duplicate(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    """Fact/SQL collection notifies metric watchers without a scan; scan runs skip them."""
    project_id, metric_id, _rule_id, _base, _sql = _seed_recent_alertable(
        sync_session_factory, monkeypatch, kind
    )
    with sync_session_factory() as session:
        watcher_id = _add_metric_watcher(session, project_id, metric_id)
        session.commit()

    _collect(kind, metric_id)

    with sync_session_factory() as session:
        [note] = session.scalars(select(Notification).where(Notification.kind == "signal")).all()
        assert note.user_id == watcher_id
        assert note.entity_type == "metric"
        assert note.entity_id == metric_id

        # Even if a scan exists and prior notifications are cleared (so dedup cannot hide
        # a duplicate), a scan run produces no signal notification for a fact/SQL metric.
        session.delete(note)
        source = session.scalars(select(DataSource)).first()
        assert source is not None
        config = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=source.id,
            project_id=project_id,
            name="Scan",
            base_query="SELECT time, event_name FROM events",
            time_column="time",
            cardinality_threshold=100,
            interval="1h",
        )
        session.add(config)
        session.commit()

        assert notification_producers.produce_notifications(session, "signals", config) == 0
        assert session.scalars(select(Notification)).all() == []


@pytest.mark.parametrize("kind", _KINDS)
def test_demo_build_stays_quiet_for_metric_signal_notifications(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    """Demo builds pass dispatch_alerts=False and produce no in-app signal notifications."""
    project_id, metric_id, _rule_id, base, _sql = _seed_recent_alertable(
        sync_session_factory, monkeypatch, kind
    )
    with sync_session_factory() as session:
        _add_metric_watcher(session, project_id, metric_id)
        session.commit()

    window = (base, base + timedelta(hours=2))
    with sync_session_factory() as session:
        demo_pipeline._collect_metrics(session, [metric_id], kinds=None, window=window)

    with sync_session_factory() as session:
        assert session.scalars(select(MetricAnomaly)).all()
        assert session.scalars(select(Notification)).all() == []


def test_the_soft_time_limit_during_notifications_ends_the_collection(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Swallowed, it would let a fact batch start its next warehouse scan after the limit."""
    _project_id, metric_id, _rule_id, _base, _sql = _seed_recent_alertable(
        sync_session_factory, monkeypatch, "sql"
    )

    def _limit(*_args: object) -> list[object]:
        raise SoftTimeLimitExceeded

    monkeypatch.setitem(notification_producers._SOURCES, "metric_signals", _limit)
    with pytest.raises(SoftTimeLimitExceeded):
        _collect("sql", metric_id)

    with sync_session_factory() as session:
        assert len(session.scalars(select(AlertDelivery)).all()) == 1
