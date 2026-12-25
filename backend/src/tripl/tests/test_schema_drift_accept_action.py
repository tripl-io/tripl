"""Accepting a schema drift updates the plan, and every drift type is in the enum."""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.field_definition import FieldDefinition
from tripl.models.schema_drift import SchemaDrift
from tripl.tests.conftest import TestSessionLocal


@pytest.mark.asyncio
async def test_schema_drift_accept_action_updates_plan(client: AsyncClient) -> None:
    await client.post(
        "/api/v1/projects",
        json={"name": "Drift Workflow", "slug": "drift-workflow", "description": ""},
    )
    event_type_resp = await client.post(
        "/api/v1/projects/drift-workflow/event-types",
        json={"name": "track", "display_name": "Track"},
    )
    event_type_id = event_type_resp.json()["id"]
    async with TestSessionLocal() as session:
        drift = SchemaDrift(
            event_type_id=uuid.UUID(event_type_id),
            scan_config_id=None,
            field_name="payload",
            drift_type="new_field",
            observed_type="JSON",
            declared_type=None,
            sample_value='{"x":1}',
        )
        session.add(drift)
        await session.commit()
        drift_id = drift.id

    resp = await client.post(
        f"/api/v1/projects/drift-workflow/event-types/drifts/{drift_id}/actions",
        json={"action": "accept", "note": "Looks expected"},
    )

    assert resp.status_code == 200
    assert resp.json()["status"] == "accepted"
    async with TestSessionLocal() as session:
        field = await session.scalar(
            select(FieldDefinition).where(
                FieldDefinition.event_type_id == uuid.UUID(event_type_id),
                FieldDefinition.name == "payload",
            )
        )
        assert field is not None
        assert field.field_type == "json"


def test_every_drift_type_the_pipeline_writes_exists_in_the_enum() -> None:
    """alert_delivery_items.drift_type is a NATIVE Postgres enum.

    A value the candidate builders write but the type does not contain fails the
    INSERT, and since dispatch runs inside collect_metrics the whole collection
    transaction dies with it. That is exactly what 'value_drift' did: the scope
    shipped in d1c2b3a4f5e6, which extended metric_scope_type and forgot
    alert_drift_type.

    SQLite stores enums as unvalidated text, so no behavioural test on this
    suite can catch it — hence checking the literals against the enum directly.
    """
    import re
    from pathlib import Path

    from tripl.models.domain_enums import AlertDriftType

    source = Path(__file__).resolve().parents[1] / "worker" / "tasks" / "metrics" / "signals.py"
    written = set(re.findall(r'drift_type=["\']([a-z_]+)["\']', source.read_text()))
    assert written, "expected to find literal drift_type assignments to check"

    known = {member.value for member in AlertDriftType}
    assert written <= known, f"drift_type values with no enum member: {sorted(written - known)}"
