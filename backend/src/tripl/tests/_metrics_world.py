"""A scan with a project, its metrics, alert rules and variables, for metrics-task tests."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.analyzers._event_generator_variables import (
    SCAN_PROVENANCE_DESCRIPTION,
)
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.models.variable import Variable
from tripl.tests._fake_warehouse import FakeWarehouse
from tripl.worker.tasks.metrics import schedule as metrics_schedule
from tripl.worker.tasks.metrics import tasks as metrics


@pytest.fixture(autouse=True)
def source_never_late(monkeypatch: MonkeyPatch) -> None:
    """Keep the source-freshness hold (#269) out of these tests.

    They pin the collection window with ``_latest_complete_boundary`` but freshness is
    judged against the wall clock, and ``_ANOMALY_BASE`` is fixed at import
    time. A suite that crosses an hour boundary between import and the test
    reads the source as late and holds the very drops these tests assert on.
    The hold has its own tests in ``test_source_freshness.py``.
    """
    monkeypatch.setattr(metrics, "is_holding", lambda freshness: False)


def _create_scan_config(session: Session, *, with_event_type: bool = False) -> ScanConfig:
    project = Project(
        id=uuid.uuid4(),
        name="Metrics Project",
        slug=f"metrics-{uuid.uuid4().hex[:8]}",
        description="",
    )
    data_source = DataSource(
        id=uuid.uuid4(),
        name=f"Metrics DS {uuid.uuid4().hex[:8]}",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    session.add_all([project, data_source])

    event_type_id = None
    if with_event_type:
        event_type = EventType(
            id=uuid.uuid4(),
            project_id=project.id,
            name="structured",
            display_name="Structured",
            description="",
        )
        session.add(event_type)
        event_type_id = event_type.id

    config = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=data_source.id,
        project_id=project.id,
        event_type_id=event_type_id,
        name="Structured Events",
        base_query="SELECT time, event_name FROM events",
        time_column="time",
        cardinality_threshold=100,
        interval="1h",
    )
    session.add(config)
    session.commit()
    return config


# Fresh, hour-aligned base for the anomaly-history fixture so the detected drop's
# bucket stays inside the wall-clock signal freshness horizon. Callers that assert
# an OPEN signal / queued alert pass base=_ANOMALY_BASE; the other callers keep the
# historical 2026-01-01 anchor (behaviourally identical for them — they do not
# assert on signal freshness). Persisted buckets are UTC aware.
_ANOMALY_BASE = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=11)


def _seed_anomaly_scan_state(
    session: Session, *, base: datetime = datetime(2026, 1, 1, 0, 0)
) -> tuple[ScanConfig, EventType, Event]:
    config = _create_scan_config(session, with_event_type=True)
    assert config.event_type_id is not None

    session.add(
        ProjectAnomalySettings(
            project_id=config.project_id,
            anomaly_detection_enabled=True,
            # Pinned so the small crafted series stay eligible; these tests
            # exercise recompute/dispatch mechanics, not the product defaults.
            sigma_threshold=3.0,
            min_expected_count=10,
        )
    )
    event_type = session.get(EventType, config.event_type_id)
    assert event_type is not None
    event = Event(
        id=uuid.uuid4(),
        project_id=config.project_id,
        event_type_id=event_type.id,
        name="event_name=Login",
        description="",
        status="implemented",
    )
    session.add(event)

    for hour in range(10):
        bucket = base + timedelta(hours=hour)
        session.add(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_id=event.id,
                event_type_id=None,
                bucket=bucket,
                count=10,
            )
        )
        session.add(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_id=None,
                event_type_id=event_type.id,
                bucket=bucket,
                count=10,
            )
        )

    session.commit()
    return config, event_type, event


def _seed_alert_rule(
    session: Session,
    config: ScanConfig,
    *,
    destination_type: str = "slack",
    include_schema_drifts: bool = False,
) -> AlertRule:
    destination = AlertDestination(
        id=uuid.uuid4(),
        project_id=config.project_id,
        type=destination_type,
        name=f"Dest {destination_type}",
        enabled=True,
        webhook_url_encrypted="secret",
        bot_token_encrypted="secret",
        chat_id="-100",
    )
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name="Rule",
        enabled=True,
        include_project_total=True,
        include_event_types=True,
        include_events=True,
        include_schema_drifts=include_schema_drifts,
        notify_on_spike=True,
        notify_on_drop=True,
        min_percent_delta=0,
        min_absolute_delta=0,
        min_expected_count=0,
        cooldown_minutes=1440,
    )
    session.add_all([destination, rule])
    return rule


def _seed_drop_anomaly(
    session: Session,
    config: ScanConfig,
    event: Event,
    *,
    bucket: datetime,
) -> MetricAnomaly:
    anomaly = MetricAnomaly(
        id=uuid.uuid4(),
        scan_config_id=config.id,
        scope_type="event",
        scope_ref=str(event.id),
        event_id=event.id,
        event_type_id=None,
        bucket=bucket,
        actual_count=0,
        expected_count=10,
        stddev=1,
        z_score=-10,
        direction="drop",
    )
    session.add(anomaly)
    return anomaly


def _current_hour_boundary() -> datetime:
    """The boundary the dispatcher will floor to for a 1h config (its own helper)."""
    return metrics_schedule._floor_to_interval(datetime.now(UTC), timedelta(hours=1))


def _sampling_warehouse() -> FakeWarehouse:
    """The scheduled collector's warehouse surface, JSON column included."""
    return FakeWarehouse(
        columns={"time": "DateTime", "event_name": "String", "payload": "JSON"},
        count_rows=[],
        json_samples={"payload": {"user.plan": ['"pro"', '"free"']}},
    )


def _seed_scan_created_variable(
    session: Session,
    config: ScanConfig,
    *,
    source_name: str,
    column_type: str | None = None,
) -> Variable:
    """A variable in exactly the state a scan leaves behind, and nothing else.

    The provenance description is the ONLY marker the model carries — there is
    no ``created_by`` column — so a row without it reads as ``user_edited`` to
    the retirement predicate and can never be swept. That is why the other
    variables this module seeds are untouched by the sweep below:
    ``_seed_json_path_variable`` leaves ``description`` at its ``""`` default.

    ``column_type`` seeds the column the variable was minted from: a
    FieldDefinition named for the base column (``payload`` for
    ``payload.user.adana``) with that ``field_type`` on the config's event
    type. That stored type is what ``retire_unused_variables`` reads to tell a
    JSON-derived variable from a scalar-derived one when a scheduled run asks
    it to defer the latter; left ``None``, no FieldDefinition
    exists and the sweep's conservative default calls the variable
    scalar-derived. Seeding one column twice reuses the row — a FieldDefinition
    name is unique per event type.
    """
    if column_type is not None:
        assert config.event_type_id is not None
        column = source_name.partition(".")[0]
        already_seeded = session.scalar(
            select(FieldDefinition.id).where(
                FieldDefinition.event_type_id == config.event_type_id,
                FieldDefinition.name == column,
            )
        )
        if already_seeded is None:
            session.add(
                FieldDefinition(
                    id=uuid.uuid4(),
                    event_type_id=config.event_type_id,
                    name=column,
                    display_name=column,
                    field_type=column_type,
                    is_required=False,
                    description="",
                )
            )
    variable = Variable(
        id=uuid.uuid4(),
        project_id=config.project_id,
        name=source_name.rpartition(".")[2],
        source_name=source_name,
        description=SCAN_PROVENANCE_DESCRIPTION,
        variable_type="string",
        bindings=[source_name],
    )
    session.add(variable)
    session.commit()
    return variable
