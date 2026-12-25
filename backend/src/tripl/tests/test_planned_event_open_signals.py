"""A planned-event anomaly is drawn on every chart and is an open signal nowhere."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.event_metric import EventMetric
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.planned_event import PlannedEvent
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_signal_count_parity import (
    _BUCKET,
    _DAILY_BUCKET,
    _create_data_source,
    _create_event_type,
    _create_scan,
    _metric_anomaly,
    _metric_signal_surfaces,
    _seed_daily_catalog_metric,
)

_SCOPES = ("event", "event_type", "project_total")


def _planned_event(project_id: uuid.UUID, bucket: datetime) -> PlannedEvent:
    return PlannedEvent(
        id=uuid.uuid4(),
        project_id=project_id,
        label="campaign",
        starts_at=bucket,
        ends_at=bucket + timedelta(hours=1),
    )


async def _seed_scope(
    client: AsyncClient,
    slug: str,
    scope: str,
    *,
    older_unplanned: datetime | None,
    outage: bool = False,
) -> str:
    """One scope with a planned anomaly at ``_BUCKET``; returns its drilldown URL."""
    project = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert project.status_code == 201
    project_id = uuid.UUID(project.json()["id"])
    data_source_id = await _create_data_source(client, f"Warehouse {slug}")
    type_id = await _create_event_type(client, slug, "watched_type")
    other_type_id = await _create_event_type(client, slug, "other_type")
    scan_id = uuid.UUID(await _create_scan(client, slug, data_source_id, "Scan"))
    base = f"/api/v1/projects/{slug}"

    event_id: uuid.UUID | None = None
    if scope == "event":
        event = await client.post(
            f"{base}/events", json={"event_type_id": type_id, "name": "watched_event"}
        )
        assert event.status_code == 201, event.text
        event_id = uuid.UUID(event.json()["id"])
        scope_ref, url = str(event_id), f"{base}/events/{event_id}/metrics"
    elif scope == "event_type":
        scope_ref, url = type_id, f"{base}/event-types/{type_id}/metrics"
    else:
        scope_ref, url = str(scan_id), f"{base}/metrics/total?scan_config_id={scan_id}"

    def _metric(bucket: datetime, *, event_type_id: str) -> EventMetric:
        return EventMetric(
            id=uuid.uuid4(),
            scan_config_id=scan_id,
            event_id=event_id,
            event_type_id=None if event_id else uuid.UUID(event_type_id),
            bucket=bucket,
            count=42,
        )

    def _anomaly(bucket: datetime) -> MetricAnomaly:
        return MetricAnomaly(
            id=uuid.uuid4(),
            scan_config_id=scan_id,
            scope_type=scope,
            scope_ref=scope_ref,
            event_id=event_id,
            event_type_id=uuid.UUID(type_id) if scope == "event_type" else None,
            bucket=bucket,
            actual_count=99,
            expected_count=40,
            stddev=5,
            z_score=8,
            direction="spike",
        )

    async with TestSessionLocal() as session:
        planned = _planned_event(project_id, _BUCKET)
        session.add(planned)
        await session.flush()
        tagged = _anomaly(_BUCKET)
        tagged.planned_event_id = planned.id
        session.add(tagged)
        if outage:
            assert older_unplanned is not None
            dropped = _anomaly(older_unplanned)
            dropped.actual_count, dropped.z_score, dropped.direction = 0, -20, "drop"
            session.add(dropped)
            session.add(_metric(older_unplanned, event_type_id=type_id))
            # The scan is still collecting. For the project total the row of
            # another type would be the scope's own head, so it has none.
            if scope == "event":
                alive = _metric(_BUCKET, event_type_id=type_id)
                alive.event_id, alive.event_type_id = None, uuid.UUID(other_type_id)
                session.add(alive)
            elif scope == "event_type":
                session.add(_metric(_BUCKET, event_type_id=other_type_id))
        else:
            session.add(_metric(_BUCKET, event_type_id=type_id))
            if older_unplanned is not None:
                session.add(_anomaly(older_unplanned))
        await session.commit()
    return url


@pytest.mark.parametrize("scope", _SCOPES)
async def test_drilldown_reports_no_signal_for_a_planned_anomaly(
    client: AsyncClient, scope: str
) -> None:
    url = await _seed_scope(client, "planned-only", scope, older_unplanned=None)

    body = (await client.get(url)).json()

    assert body["latest_signal"] is None
    assert any(point["is_anomaly"] for point in body["data"]), "the chart marker stays"


@pytest.mark.parametrize("scope", _SCOPES)
async def test_drilldown_signals_the_newest_unplanned_anomaly(
    client: AsyncClient, scope: str
) -> None:
    older = _BUCKET - timedelta(hours=2)
    url = await _seed_scope(client, "planned-newer", scope, older_unplanned=older)

    signal = (await client.get(url)).json()["latest_signal"]

    assert signal is not None
    assert datetime.fromisoformat(signal["bucket"]) == older


@pytest.mark.parametrize("scope", ("event", "event_type"))
async def test_planned_row_in_range_does_not_hide_an_older_open_outage(
    client: AsyncClient, scope: str
) -> None:
    anchor = _BUCKET - timedelta(days=5)
    url = await _seed_scope(client, "planned-outage", scope, older_unplanned=anchor, outage=True)

    body = (
        await client.get(url, params={"from": (_BUCKET - timedelta(days=1)).isoformat()})
    ).json()

    assert body["latest_signal"] is not None
    assert datetime.fromisoformat(body["latest_signal"]["bucket"]) == anchor


async def _tag_metric_anomaly(metric_id: str) -> None:
    async with TestSessionLocal() as session:
        metric = await session.get(MetricDefinition, uuid.UUID(metric_id))
        assert metric is not None
        planned = _planned_event(metric.project_id, _DAILY_BUCKET)
        session.add(planned)
        await session.flush()
        anomaly = await session.scalar(
            select(MetricAnomaly).where(MetricAnomaly.scope_ref == metric_id)
        )
        assert anomaly is not None
        anomaly.planned_event_id = planned.id
        await session.commit()


async def test_planned_metric_anomaly_is_open_on_no_surface(client: AsyncClient) -> None:
    slug = "planned-metric"
    metric_id = await _seed_daily_catalog_metric(client, slug, inherits_scan_grid=False)
    await _tag_metric_anomaly(metric_id)

    surfaces = await _metric_signal_surfaces(client, slug, metric_id)

    assert surfaces == {
        "page": 0,
        "page_state": None,
        "badge": 0,
        "list": False,
        "drilldown": False,
    }


async def test_older_unplanned_metric_anomaly_stays_open_on_every_surface(
    client: AsyncClient,
) -> None:
    slug = "planned-metric-newer"
    metric_id = await _seed_daily_catalog_metric(client, slug, inherits_scan_grid=False)
    await _tag_metric_anomaly(metric_id)
    older = _DAILY_BUCKET - timedelta(days=1)
    async with TestSessionLocal() as session:
        session.add(_metric_anomaly(metric_id, bucket=older))
        session.add(
            MetricValue(
                id=uuid.uuid4(),
                metric_definition_id=uuid.UUID(metric_id),
                bucket=older,
                value=99.0,
            )
        )
        await session.commit()

    # A range that holds only the planned row still reaches back to the open one.
    surfaces = await _metric_signal_surfaces(
        client, slug, metric_id, series_time_from=_DAILY_BUCKET
    )

    assert (surfaces["page"], surfaces["list"], surfaces["drilldown"]) == (1, True, True)
