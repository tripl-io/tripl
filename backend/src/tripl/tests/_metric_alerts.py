"""A catalog metric that spiked, with a rule that watches it."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricStatus,
)
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.worker.tasks.metrics import detect as metrics_detect

# 1h-aligned buckets used by the sync detect/dispatch tests. Anchored to a recent
# wall-clock hour so the seeded spike's bucket stays inside the signal freshness
# horizon (classify keeps a latest_scan signal only while its bucket is newer than
# now - max(24h, 3*interval)). Stored buckets are UTC aware, and all
# relative-to-_BASE assertions use the same convention.
_BASE = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=12)
_SPIKE_HOUR = 9
_EVAL_FROM = _BASE + timedelta(hours=8)
_EVAL_TO = _BASE + timedelta(hours=10)


def _seed_project(session: Session, *, detect_metrics: bool = True) -> ScanConfig:
    project = Project(
        id=uuid.uuid4(),
        name="Metric Scope",
        slug=f"metric-scope-{uuid.uuid4().hex[:8]}",
        description="",
    )
    data_source = DataSource(
        id=uuid.uuid4(),
        name=f"DS {uuid.uuid4().hex[:8]}",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    config = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=data_source.id,
        project_id=project.id,
        name="Scan",
        base_query="SELECT time, event_name FROM events",
        time_column="time",
        cardinality_threshold=100,
        interval="1h",
    )
    settings = ProjectAnomalySettings(
        project_id=project.id,
        anomaly_detection_enabled=True,
        detect_metrics=detect_metrics,
        # Pinned so the small crafted series (baseline ~10) stay eligible; these
        # tests exercise scope/cooldown mechanics, not the product defaults.
        sigma_threshold=3.0,
        min_expected_count=10,
    )
    session.add_all([project, data_source, config, settings])
    session.commit()
    return config


def _add_metric(
    session: Session,
    config: ScanConfig,
    *,
    kind: MetricKind,
    name: str,
    aggregation: MetricAggregation | None = None,
    composition: MetricComposition | None = None,
    anomaly_enabled: bool = True,
    interval: str | None = "1h",
    status: MetricStatus = MetricStatus.active,
) -> MetricDefinition:
    metric = MetricDefinition(
        id=uuid.uuid4(),
        project_id=config.project_id,
        name=name,
        display_name=name.upper(),
        kind=kind.value,
        aggregation=aggregation.value if aggregation else None,
        composition=composition.value if composition else None,
        config={},
        data_source_id=config.data_source_id,
        interval=interval,
        status=status.value,
        anomaly_detection_enabled=anomaly_enabled,
    )
    session.add(metric)
    session.commit()
    return metric


def _seed_values_at(
    session: Session,
    metric: MetricDefinition,
    values: dict[datetime, float],
    *,
    scan_config_id: uuid.UUID | None = None,
) -> None:
    for bucket, value in values.items():
        session.add(
            MetricValue(
                id=uuid.uuid4(),
                metric_definition_id=metric.id,
                scan_config_id=scan_config_id,
                bucket=bucket,
                value=value,
            )
        )
    session.commit()


def _seed_values(
    session: Session,
    metric: MetricDefinition,
    values: dict[int, float],
    *,
    scan_config_id: uuid.UUID | None = None,
) -> None:
    _seed_values_at(
        session,
        metric,
        {_BASE + timedelta(hours=hour): value for hour, value in values.items()},
        scan_config_id=scan_config_id,
    )


def _seed_spiked_metric(session: Session) -> tuple[ScanConfig, MetricDefinition]:
    config = _seed_project(session)
    metric = _add_metric(
        session,
        config,
        kind=MetricKind.fact,
        aggregation=MetricAggregation.count,
        composition=MetricComposition.single,
        name="signups",
    )
    baseline = {hour: 10.0 for hour in range(_SPIKE_HOUR)}
    baseline[_SPIKE_HOUR] = 100.0
    _seed_values(session, metric, baseline)
    metrics_detect._recalculate_metric_anomalies(
        session,
        config,
        evaluation_start=_EVAL_FROM,
        evaluation_end=_EVAL_TO,
    )
    session.commit()
    return config, metric


def _add_rule(session: Session, config: ScanConfig, *, include_metrics: bool) -> AlertRule:
    destination = AlertDestination(
        id=uuid.uuid4(),
        project_id=config.project_id,
        type="slack",
        name="Main Slack",
        enabled=True,
        webhook_url_encrypted="secret",
    )
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name="Metric Rule",
        enabled=True,
        include_project_total=False,
        include_event_types=False,
        include_events=False,
        include_schema_drifts=False,
        include_distribution_drifts=False,
        include_release_regressions=False,
        include_metrics=include_metrics,
        notify_on_spike=True,
        notify_on_drop=False,
        min_percent_delta=0,
        min_absolute_delta=0,
        min_expected_count=0,
        cooldown_minutes=1440,
    )
    session.add_all([destination, rule])
    session.commit()
    return rule


def _seed_metric_alerting(session: Session) -> tuple[ScanConfig, AlertRule, str, datetime]:
    """A spiked catalog metric with a rule that alerts on it, plus its scope key."""
    from tripl.tests._metric_alerts import _add_rule, _seed_spiked_metric

    config, metric = _seed_spiked_metric(session)
    rule = _add_rule(session, config, include_metrics=True)
    anomaly = session.execute(
        select(MetricAnomaly).where(MetricAnomaly.scope_ref == str(metric.id))
    ).scalar_one()
    assert anomaly.scan_config_id is None, "a metric anomaly is project-global; that is the premise"
    return config, rule, str(metric.id), anomaly.bucket
