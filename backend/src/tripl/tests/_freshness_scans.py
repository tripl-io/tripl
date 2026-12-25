"""An hourly scan whose events stopped arriving, and a rule that alerts on it."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.tests._sqlite import add_parents_first

_SCAN_NAME = "Warehouse events"


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _seed(
    session: Session,
    *,
    include_source_freshness: bool = True,
    last_event_age: timedelta = timedelta(hours=7),
    last_collection_age: timedelta = timedelta(minutes=5),
    cooldown_minutes: int = 1440,
) -> tuple[ScanConfig, AlertRule]:
    """An hourly scan whose newest event is ``last_event_age`` old.

    The project settles ingestion for 120 minutes, so the late threshold is
    ``max(3 × 1h, 2h + 1h) = 3h`` — a 7h-old newest event is late, while the
    scan itself collected minutes ago and is not overdue.
    """
    now = _now()
    project = Project(
        id=uuid.uuid4(),
        name="Freshness",
        slug=f"freshness-{uuid.uuid4().hex[:8]}",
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
        name=_SCAN_NAME,
        base_query="SELECT time, event_name FROM events",
        time_column="time",
        cardinality_threshold=100,
        interval="1h",
        last_event_at=now - last_event_age,
        last_collection_at=now - last_collection_age,
    )
    settings = ProjectAnomalySettings(
        project_id=project.id,
        anomaly_detection_enabled=True,
        sigma_threshold=3.0,
        min_expected_count=10,
        anomaly_ingestion_settling_minutes=120,
    )
    destination = AlertDestination(
        id=uuid.uuid4(),
        project_id=project.id,
        type="slack",
        name="Slack",
        enabled=True,
        webhook_url_encrypted="secret",
    )
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name="Everything",
        enabled=True,
        include_project_total=True,
        include_event_types=True,
        include_events=True,
        include_source_freshness=include_source_freshness,
        notify_on_spike=True,
        notify_on_drop=True,
        # The measured volume defaults. A delay must not be gated on them:
        # its actual/expected are hours, not counts.
        min_percent_delta=100,
        min_absolute_delta=0,
        min_expected_count=10,
        cooldown_minutes=cooldown_minutes,
    )
    add_parents_first(session, [project, data_source, config, settings, destination, rule])
    session.commit()
    return config, rule
