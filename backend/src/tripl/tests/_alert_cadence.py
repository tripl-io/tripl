"""A rule on a daily cadence with an anomaly to deliver."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.tests._sqlite import add_parents_first
from tripl.worker.tasks.metrics import dispatch as metrics_dispatch

# Recent, hour-aligned and tz-naive, matching the sync fixtures' bucket columns.
_BUCKET = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
# Fires once a day at 09:00; with a watermark of "just now" nothing is due, so
# the buffer accumulates and no digest can go out on its own schedule.
_DAILY = "0 9 * * *"


def _seed(
    session: Session,
    *,
    cron: str | None,
    destination_count: int = 1,
) -> tuple[Project, ScanConfig, list[AlertDestination], EventType]:
    """A project with one scan, one event type, and N destinations on a cadence."""
    project = Project(
        id=uuid.uuid4(),
        name="Cadence",
        slug=f"cadence-{uuid.uuid4().hex[:8]}",
        description="",
        timezone="UTC",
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
        sigma_threshold=3.0,
        min_expected_count=10,
    )
    event_type = EventType(
        id=uuid.uuid4(),
        project_id=project.id,
        name="page",
        display_name="Page",
        description="",
    )
    add_parents_first(session, [project, data_source, config, settings, event_type])

    destinations: list[AlertDestination] = []
    for index in range(destination_count):
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=project.id,
            type="slack",
            name=f"Slack {index}",
            enabled=True,
            webhook_url_encrypted="secret",
            delivery_schedule_cron=cron,
            # A destination on a cadence carries a fresh watermark, so nothing
            # is due and the buffer is genuinely being HELD.
            last_flushed_at=datetime.now(UTC) if cron is not None else None,
        )
        session.add(destination)
        session.add(
            AlertRule(
                id=uuid.uuid4(),
                destination_id=destination.id,
                name="Everything",
                enabled=True,
                include_project_total=False,
                include_event_types=True,
                include_events=False,
                notify_on_spike=True,
                notify_on_drop=True,
                min_percent_delta=0,
                min_absolute_delta=0,
                min_expected_count=0,
                # The default. Load-bearing for these tests: it is long enough
                # that a scope already reported stays quiet, so a second
                # delivery cannot be explained away as the cooldown lapsing.
                cooldown_minutes=1440,
            )
        )
        destinations.append(destination)
    session.commit()
    return project, config, destinations, event_type


def _fire_anomaly(
    session: Session,
    config: ScanConfig,
    event_type: EventType,
    *,
    actual: float = 200.0,
    direction: str = "spike",
    bucket: datetime = _BUCKET,
) -> None:
    """Replace the scope's live anomaly, the way a recalculation would.

    The stored bucket goes in too: dispatch only treats a scope as a live
    candidate while the scan has metrics for it.

    ``direction`` and ``bucket`` are what the FLIP case needs. The same scope
    moving the other way is a different incident — its own buffered row, its own
    ``correlation_group_id`` — and it has to arrive on a strictly newer bucket,
    or dispatch's freshness half refuses to re-offer the scope at all once it
    has been notified.
    """
    session.execute(delete(MetricAnomaly).where(MetricAnomaly.scan_config_id == config.id))
    session.add(
        EventMetric(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            event_id=None,
            event_type_id=event_type.id,
            bucket=bucket,
            count=int(actual),
        )
    )
    session.add(
        MetricAnomaly(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            event_type_id=event_type.id,
            event_id=None,
            scope_type="event_type",
            scope_ref=str(event_type.id),
            bucket=bucket,
            direction=direction,
            actual_count=actual,
            expected_count=10.0,
            stddev=1.0,
            z_score=10.0 if direction == "spike" else -10.0,
        )
    )
    session.commit()


def _collect(factory: sessionmaker[Session], config_id: uuid.UUID) -> list[uuid.UUID]:
    """One metrics collection's alert pass."""
    with factory() as session:
        config = session.get(ScanConfig, config_id)
        assert config is not None
        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.commit()
        return delivery_ids
