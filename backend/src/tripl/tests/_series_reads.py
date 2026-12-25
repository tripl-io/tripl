"""A detection seed that counts its series reads."""

import contextlib
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

from sqlalchemy import event as sa_event
from sqlalchemy.orm import Session

from tripl.models.data_source import DataSource
from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.event_type import EventType
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig

_HOUR = timedelta(hours=1)
_BUCKETS = 60
_WINDOW = 10
_BASE = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - _HOUR * _BUCKETS
_PLATFORMS = ("android", "ios")


def _spike_offset(index: int) -> int:
    return _BUCKETS - _WINDOW + index % 8


def _seed(session: Session, events: int) -> tuple[ScanConfig, list[uuid.UUID]]:
    """``events`` events, each its own event type, with one spike at its own bucket."""
    project = Project(id=uuid.uuid4(), name="P", slug=f"p-{uuid.uuid4().hex[:8]}", description="")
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
    config = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=source.id,
        project_id=project.id,
        name="Scan",
        base_query="SELECT time, event_name FROM events",
        time_column="time",
        platform_column="platform",
        interval="1h",
    )
    session.add_all(
        [
            project,
            source,
            config,
            ProjectAnomalySettings(
                project_id=project.id,
                anomaly_detection_enabled=True,
                detect_project_total=True,
                detect_event_types=True,
                detect_events=True,
                detect_metrics=False,
                detect_platform_breakdowns=True,
                sigma_threshold=3.0,
                min_expected_count=10,
                baseline_window_buckets=14,
                min_history_buckets=14,
            ),
        ]
    )
    session.flush()
    event_ids: list[uuid.UUID] = []
    for index in range(events):
        event_type = EventType(
            id=uuid.uuid4(),
            project_id=project.id,
            name=f"type{index}",
            display_name=f"Type {index}",
            description="",
        )
        session.add(event_type)
        session.flush()
        event = Event(
            id=uuid.uuid4(),
            project_id=project.id,
            event_type_id=event_type.id,
            name=f"event{index}",
            description="",
            status="implemented",
        )
        session.add(event)
        session.flush()
        event_ids.append(event.id)
        for offset in range(_BUCKETS):
            per_platform = 1000 if offset == _spike_offset(index) else 100 + offset % 3
            for owner in ({"event_id": event.id}, {"event_type_id": event_type.id}):
                bucket = _BASE + _HOUR * offset
                session.add(
                    EventMetric(
                        id=uuid.uuid4(),
                        scan_config_id=config.id,
                        bucket=bucket,
                        count=per_platform * len(_PLATFORMS),
                        **owner,
                    )
                )
                session.add_all(
                    EventMetricBreakdown(
                        id=uuid.uuid4(),
                        scan_config_id=config.id,
                        bucket=bucket,
                        breakdown_column="platform",
                        breakdown_value=platform,
                        is_other=False,
                        count=per_platform,
                        **owner,
                    )
                    for platform in _PLATFORMS
                )
    session.commit()
    return config, event_ids


@contextlib.contextmanager
def _series_reads(session: Session) -> Iterator[list[str]]:
    """The SELECTs over the stored series tables issued inside the block."""
    seen: list[str] = []

    def record(_c: object, _cur: object, sql: str, *_: object) -> None:
        if sql.startswith("SELECT") and "FROM event_metric" in sql:
            seen.append(sql)

    engine = session.get_bind()
    sa_event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        sa_event.remove(engine, "before_cursor_execute", record)
