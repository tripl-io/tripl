"""An event with every kind of reference a delete has to handle."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.alert_rule_filter import AlertRuleFilter
from tripl.models.data_source import DataSource
from tripl.models.event import Event
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.scan_config import ScanConfig
from tripl.tests.conftest import TestSessionLocal

_BUCKET = datetime(2026, 8, 1, tzinfo=UTC)


@dataclass(frozen=True)
class _Fixture:
    """One project, two event types, one event each. Only ``doomed`` dies.

    The survivor sits under its OWN event type so that all three delete doors
    remove exactly the same single event — the event-type door would otherwise
    take the control row with it.
    """

    slug: str
    project_id: uuid.UUID
    branch_id: uuid.UUID
    doomed_event_type_id: uuid.UUID
    survivor_event_type_id: uuid.UUID
    doomed_id: uuid.UUID
    survivor_id: uuid.UUID
    scan_config_id: uuid.UUID

    @property
    def doomed_ref(self) -> str:
        return str(self.doomed_id)

    @property
    def survivor_ref(self) -> str:
        return str(self.survivor_id)


async def _create_event_type(client: AsyncClient, slug: str, name: str) -> tuple[str, str]:
    response = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={
            "name": name,
            "display_name": name.replace("_", " ").title(),
            "field_definitions": [
                {"name": "payload", "display_name": "Payload", "field_type": "json"}
            ],
        },
    )
    assert response.status_code == 201, response.text
    event_type_id = response.json()["id"]

    fields = await client.get(f"/api/v1/projects/{slug}/event-types/{event_type_id}/fields")
    assert fields.status_code == 200, fields.text
    return event_type_id, fields.json()[0]["id"]


async def _create_event(client: AsyncClient, slug: str, event_type_id: str, name: str) -> str:
    response = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={"event_type_id": event_type_id, "name": name, "field_values": []},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _seed_scan_config(project_id: uuid.UUID, name: str) -> uuid.UUID:
    """A scan config to hang anomalies off: their FK to it is NOT nullable."""
    async with TestSessionLocal() as session:
        data_source = DataSource(
            id=uuid.uuid4(),
            name=f"{name} DS",
            db_type="clickhouse",
            host="localhost",
            port=8123,
            database_name="default",
            username="default",
            password_encrypted="",
        )
        scan_config = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=data_source.id,
            project_id=project_id,
            name=name,
            base_query="SELECT * FROM events",
            time_column="created_at",
            cardinality_threshold=100,
            interval="1h",
        )
        session.add_all([data_source, scan_config])
        await session.commit()
        return scan_config.id


async def _seed_project(client: AsyncClient, slug: str) -> _Fixture:
    project = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert project.status_code == 201, project.text
    project_id = uuid.UUID(project.json()["id"])

    doomed_type_id, _ = await _create_event_type(client, slug, "checkout")
    survivor_type_id, _ = await _create_event_type(client, slug, "signup")
    doomed_id = uuid.UUID(await _create_event(client, slug, doomed_type_id, "checkout_started"))
    survivor_id = uuid.UUID(await _create_event(client, slug, survivor_type_id, "signup_started"))

    async with TestSessionLocal() as session:
        doomed = await session.get(Event, doomed_id)
        assert doomed is not None
        branch_id = doomed.branch_id

    return _Fixture(
        slug=slug,
        project_id=project_id,
        branch_id=branch_id,
        doomed_event_type_id=uuid.UUID(doomed_type_id),
        survivor_event_type_id=uuid.UUID(survivor_type_id),
        doomed_id=doomed_id,
        survivor_id=survivor_id,
        scan_config_id=await _seed_scan_config(project_id, "Main scan"),
    )


def _anomaly(fx: _Fixture, *, event_id: uuid.UUID | None, scope_ref: str, bucket: datetime):
    return MetricAnomaly(
        id=uuid.uuid4(),
        scan_config_id=fx.scan_config_id,
        scope_type="event",
        scope_ref=scope_ref,
        event_id=event_id,
        event_type_id=None,
        bucket=bucket,
        actual_count=100.0,
        expected_count=10.0,
        stddev=1.0,
        z_score=9.0,
        effective_stddev=1.0,
        detector_kind="phase",
        direction="spike",
    )


async def _create_destination(client: AsyncClient, slug: str) -> str:
    response = await client.post(
        f"/api/v1/projects/{slug}/alert-destinations",
        json={
            "type": "slack",
            "name": "Main Slack",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T000/B000/XXX",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _create_rule(
    client: AsyncClient,
    slug: str,
    destination_id: str,
    *,
    name: str,
    filters: list[dict[str, object]],
) -> uuid.UUID:
    response = await client.post(
        f"/api/v1/projects/{slug}/alert-destinations/{destination_id}/rules",
        json={"name": name, "enabled": True, "filters": filters},
    )
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["id"])


async def _delete_event_type(client: AsyncClient, fx: _Fixture) -> None:
    response = await client.delete(
        f"/api/v1/projects/{fx.slug}/event-types/{fx.doomed_event_type_id}"
    )
    assert response.status_code == 204, response.text


async def _filter_rows(rule_id: uuid.UUID) -> list[tuple[str, str, list[str]]]:
    async with TestSessionLocal() as session:
        rows = (
            (
                await session.execute(
                    select(AlertRuleFilter)
                    .where(AlertRuleFilter.rule_id == rule_id)
                    .order_by(AlertRuleFilter.position, AlertRuleFilter.created_at)
                )
            )
            .scalars()
            .all()
        )
        return [(row.field, row.operator, list(row.values or [])) for row in rows]


async def _branch(client: AsyncClient, slug: str, name: str) -> str:
    response = await client.post(f"/api/v1/projects/{slug}/branches", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]
