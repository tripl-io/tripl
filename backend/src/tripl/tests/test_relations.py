import pytest
from httpx import AsyncClient

from tripl.tests._plan_rows import _setup_relation


@pytest.mark.asyncio
async def test_create_relation(client: AsyncClient):
    pv_id, se_id, pv_field_id, se_field_id = await _setup_relation(client)
    resp = await client.post(
        "/api/v1/projects/rel-proj/relations",
        json={
            "source_event_type_id": se_id,
            "target_event_type_id": pv_id,
            "source_field_id": se_field_id,
            "target_field_id": pv_field_id,
            "relation_type": "belongs_to",
        },
    )
    assert resp.status_code == 201


@pytest.mark.asyncio
async def test_list_relations(client: AsyncClient):
    pv_id, se_id, pv_f, se_f = await _setup_relation(client, "rel-list")
    await client.post(
        "/api/v1/projects/rel-list/relations",
        json={
            "source_event_type_id": se_id,
            "target_event_type_id": pv_id,
            "source_field_id": se_f,
            "target_field_id": pv_f,
        },
    )
    resp = await client.get("/api/v1/projects/rel-list/relations")
    assert resp.status_code == 200
    assert len(resp.json()) == 1


@pytest.mark.asyncio
async def test_delete_relation(client: AsyncClient):
    pv_id, se_id, pv_f, se_f = await _setup_relation(client, "rel-del")
    create = await client.post(
        "/api/v1/projects/rel-del/relations",
        json={
            "source_event_type_id": se_id,
            "target_event_type_id": pv_id,
            "source_field_id": se_f,
            "target_field_id": pv_f,
        },
    )
    rel_id = create.json()["id"]
    resp = await client.delete(f"/api/v1/projects/rel-del/relations/{rel_id}")
    assert resp.status_code == 204
