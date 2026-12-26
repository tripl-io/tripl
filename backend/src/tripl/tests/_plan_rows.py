"""Events, relations and snapshots, for plan diff and history tests."""

import uuid
from typing import Any

from httpx import AsyncClient

from tripl.services.plan.plan_revision_service import (
    PLAN_SNAPSHOT_VERSION,
)


def _payload(**collections: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "snapshot_version": PLAN_SNAPSHOT_VERSION,
        "event_types": [],
        "events": [],
        "variables": [],
        "meta_fields": [],
        "relations": [],
        **collections,
    }


def _event_row(
    name: str = "purchase",
    *,
    description: str = "",
    meta_values: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "id": f"event-{uuid.uuid4()}",
        "event_type_id": "type-track",
        "event_type_name": "track",
        "name": name,
        "title": "",
        "source_name": None,
        "description": description,
        "order": 0,
        "status": "draft",
        "sunset_at": None,
        "superseded_by": None,
        "owner_id": None,
        "reviewed": False,
        "metric_breakdown_columns": [],
        "field_values": [],
        "meta_values": list(meta_values or []),
        "tags": [],
        "photos": [],
    }


def _relation_row(*, description: str = "") -> dict[str, Any]:
    return {
        "id": f"relation-{uuid.uuid4()}",
        "source_event_type_id": "type-track",
        "source_event_type_name": "track",
        "target_event_type_id": "type-screen",
        "target_event_type_name": "screen",
        "source_field_name": "screen_id",
        "target_field_name": "id",
        "relation_type": "belongs_to",
        "description": description,
    }


def _copy(row: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """The same row as another side holds it: its own id, any edits applied."""
    return {**row, "id": f"copy-{uuid.uuid4()}", **changes}


async def _setup_relation(client: AsyncClient, slug: str = "rel-proj"):
    await client.post("/api/v1/projects", json={"name": "R", "slug": slug})
    r1 = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "pv", "display_name": "PV"},
    )
    r2 = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "se", "display_name": "SE"},
    )
    pv_id = r1.json()["id"]
    se_id = r2.json()["id"]
    f1 = await client.post(
        f"/api/v1/projects/{slug}/event-types/{pv_id}/fields",
        json={"name": "screen", "display_name": "Screen", "field_type": "string"},
    )
    f2 = await client.post(
        f"/api/v1/projects/{slug}/event-types/{se_id}/fields",
        json={"name": "screen", "display_name": "Screen", "field_type": "string"},
    )
    return pv_id, se_id, f1.json()["id"], f2.json()["id"]
