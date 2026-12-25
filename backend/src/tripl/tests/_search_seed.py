"""Plan entities that the search indexes."""

from __future__ import annotations

import uuid

from httpx import AsyncClient

from tripl.schemas.search import SearchResult


async def _create_event_type(
    client: AsyncClient,
    slug: str,
    *,
    name: str,
    display_name: str,
    description: str = "",
) -> tuple[str, str]:
    et_resp = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": name, "display_name": display_name, "description": description},
    )
    assert et_resp.status_code == 201
    event_type_id = et_resp.json()["id"]
    field_resp = await client.post(
        f"/api/v1/projects/{slug}/event-types/{event_type_id}/fields",
        json={
            "name": "screen",
            "display_name": "Экран",
            "field_type": "string",
            "description": "Screen or page identifier",
        },
    )
    assert field_resp.status_code == 201
    return event_type_id, field_resp.json()["id"]


async def _create_fact_table(
    client: AsyncClient,
    slug: str,
    *,
    name: str = "orders_ft",
    display_name: str = "Orders Fact",
) -> dict:
    resp = await client.post(
        f"/api/v1/projects/{slug}/fact-tables",
        json={
            "name": name,
            "display_name": display_name,
            "description": "Orders rowset",
            "sql": "SELECT created_at, amount, user_id FROM orders",
            "timestamp_column": "created_at",
            "columns": [
                {"name": "created_at", "type": "timestamp"},
                {"name": "amount", "type": "number"},
                {"name": "user_id", "type": "string"},
            ],
            "identifier_columns": ["user_id"],
            "row_filters": [{"name": "exclude_test", "sql": "is_test = 0"}],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_fact_metric(
    client: AsyncClient,
    slug: str,
    fact_table_id: str,
    *,
    name: str = "revenue_total",
    display_name: str = "Revenue Total",
    **extra: object,
) -> dict:
    resp = await client.post(
        f"/api/v1/projects/{slug}/metrics",
        json={
            "kind": "fact",
            "name": name,
            "display_name": display_name,
            "composition": "single",
            "fact_table_id": fact_table_id,
            "aggregation": "sum",
            "interval": "1h",
            "measure_column": "amount",
            **extra,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _event(title: str, score: float) -> SearchResult:
    event_id = uuid.uuid4()
    return SearchResult(
        id=uuid.uuid4(),
        entity_type="event",
        entity_id=event_id,
        parent_event_id=event_id,
        title=title,
        route_path=f"/p/demo/events/detail/{event_id}",
        score=score,
    )


def _types(items: list[SearchResult], event_type_id: uuid.UUID) -> dict[uuid.UUID, uuid.UUID]:
    return {
        item.parent_event_id: event_type_id for item in items if item.parent_event_id is not None
    }


async def _seed(client: AsyncClient, slug: str) -> tuple[str, str]:
    await client.post("/api/v1/projects", json={"name": "Variants", "slug": slug})
    first = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "screen_view", "display_name": "Screen view"},
    )
    second = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "click", "display_name": "Click"},
    )
    assert first.status_code == 201
    assert second.status_code == 201
    return first.json()["id"], second.json()["id"]
