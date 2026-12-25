"""A variable with a value-drift row."""

import uuid

from httpx import AsyncClient

from tripl.models.variable import Variable
from tripl.models.variable_value_drift import VariableValueDrift
from tripl.tests.conftest import TestSessionLocal


async def _seed(client: AsyncClient, slug: str) -> tuple[str, str]:
    """Project + event type + event + variable with documented values."""
    await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    et = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "pv", "display_name": "Page View"},
    )
    event = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={"event_type_id": et.json()["id"], "name": "Onboarding"},
    )
    variable = await client.post(
        f"/api/v1/projects/{slug}/properties",
        json={"name": "variant", "allowed_values": ["a", "b"]},
    )
    return variable.json()["id"], event.json()["id"]


async def _insert_drift(variable_id: str, event_id: str, observed: list[str]) -> str:
    async with TestSessionLocal() as session, session.begin():
        variable = await session.get(Variable, uuid.UUID(variable_id))
        drift = VariableValueDrift(
            project_id=variable.project_id,
            variable_id=uuid.UUID(variable_id),
            event_id=uuid.UUID(event_id),
            observed_values=observed,
        )
        session.add(drift)
    return str(drift.id)
