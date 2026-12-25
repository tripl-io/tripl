"""A series long enough to have a baseline."""

import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy.orm import Session

from tripl.core.analyzers.anomaly_detector import (
    AnomalyDetectionSettings,
)
from tripl.models.data_source import DataSource
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.tests._anomaly_settings import set_anomaly_settings
from tripl.tests.conftest import TestSessionLocal

_HOUR = timedelta(hours=1)
# Recent, so the 180-day anomaly retention never ages the rows out mid-test.
_BASE = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=48)
# 30 hourly buckets: too short for a phase period, so every bucket takes the
# rolling path, whose baseline is easy to reason about.
_HISTORY = 30
_SPIKE = 400
_SETTINGS = AnomalyDetectionSettings(
    baseline_window_buckets=14,
    min_history_buckets=7,
    sigma_threshold=3.0,
    min_expected_count=10.0,
)


def _counts() -> list[int]:
    # ~100 with a little jitter, and a spike on the newest bucket.
    return [100 + (index % 3) for index in range(_HISTORY - 1)] + [_SPIKE]


def _bucket(index: int) -> datetime:
    return _BASE + _HOUR * index


def _seed_scope(session: Session) -> tuple[ScanConfig, EventType]:
    project = Project(
        id=uuid.uuid4(),
        name="Baseline Band",
        slug=f"baseline-band-{uuid.uuid4().hex[:8]}",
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
        detect_metrics=False,
        baseline_window_buckets=_SETTINGS.baseline_window_buckets,
        min_history_buckets=_SETTINGS.min_history_buckets,
        sigma_threshold=_SETTINGS.sigma_threshold,
        min_expected_count=int(_SETTINGS.min_expected_count),
    )
    session.add_all([project, data_source, config, settings])
    session.flush()
    event_type = EventType(
        id=uuid.uuid4(),
        project_id=project.id,
        name="page",
        display_name="Page",
        description="",
    )
    session.add(event_type)
    session.flush()
    session.add_all(
        [
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_id=None,
                event_type_id=event_type.id,
                bucket=_bucket(index),
                count=count,
            )
            for index, count in enumerate(_counts())
        ]
    )
    session.commit()
    return config, event_type


async def _seed_route_scope(client: AsyncClient, prefix: str) -> dict[str, object]:
    """A project with one event type, one event and a scan config that counted both.

    Returns the ids the routes and assertions need. Two buckets per series: the
    first carries a stored baseline in every test that seeds one, the second
    never does, so each route test also proves the band stays off unscored points.
    """
    slug = f"{prefix}-{uuid.uuid4().hex[:8]}"
    project_resp = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert project_resp.status_code == 201, project_resp.text
    project_id = uuid.UUID(project_resp.json()["id"])
    type_resp = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "page", "display_name": "Page"},
    )
    assert type_resp.status_code == 201, type_resp.text
    event_type_id = uuid.UUID(type_resp.json()["id"])
    field_resp = await client.post(
        f"/api/v1/projects/{slug}/event-types/{event_type_id}/fields",
        json={"name": "action", "display_name": "Action", "field_type": "string"},
    )
    assert field_resp.status_code == 201, field_resp.text
    event_resp = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={
            "event_type_id": str(event_type_id),
            "name": "signup",
            "field_values": [{"field_definition_id": field_resp.json()["id"], "value": "signup"}],
        },
    )
    assert event_resp.status_code == 201, event_resp.text
    event_id = uuid.UUID(event_resp.json()["id"])
    scored, unscored = _bucket(_HISTORY - 2), _bucket(_HISTORY - 1)

    async with TestSessionLocal() as session:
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
            project_id=project_id,
            name="Scan",
            base_query="SELECT time, event_name FROM events",
            time_column="time",
            cardinality_threshold=100,
            interval="1h",
        )
        session.add_all(
            [
                data_source,
                config,
            ]
        )
        await set_anomaly_settings(session, project_id, anomaly_detection_enabled=True)
        await session.flush()
        session.add_all(
            [
                EventMetric(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    event_id=row_event_id,
                    # An event row carries no type id: the type row owns the
                    # (config, type, bucket) key.
                    event_type_id=None if row_event_id else event_type_id,
                    bucket=bucket,
                    count=100,
                )
                for bucket in (scored, unscored)
                for row_event_id in (event_id, None)
            ]
        )
        await session.commit()
        config_id = config.id

    return {
        "slug": slug,
        "event_type_id": event_type_id,
        "event_id": event_id,
        "config_id": config_id,
        "scored": scored,
        "unscored": unscored,
    }


def _point_at(data: list[dict[str, object]], bucket: datetime) -> dict[str, object]:
    wanted = bucket.astimezone(UTC)
    for point in data:
        raw = point["bucket"]
        assert isinstance(raw, str)
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        if parsed == wanted:
            return point
    raise AssertionError(f"no point at {bucket.isoformat()} in {data!r}")
