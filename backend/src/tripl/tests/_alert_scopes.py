"""A project whose scans make alert scopes ready or not."""

from __future__ import annotations

import uuid

from httpx import AsyncClient

from tripl.tests.conftest import TestSessionLocal


async def _make_project(client: AsyncClient, slug: str) -> uuid.UUID:
    resp = await client.post(
        "/api/v1/projects",
        json={"name": slug, "slug": slug, "description": ""},
    )
    assert resp.status_code == 201
    return uuid.UUID(resp.json()["id"])


async def _make_scan(
    client: AsyncClient,
    slug: str,
    *,
    distribution_drift_fields: list[str],
) -> uuid.UUID:
    data_source_resp = await client.post(
        "/api/v1/data-sources",
        json={
            "name": f"Warehouse {slug}",
            "db_type": "clickhouse",
            "host": "localhost",
            "port": 8123,
            "database_name": "analytics",
            "username": "default",
            "password": "",
        },
    )
    assert data_source_resp.status_code == 201
    scan_resp = await client.post(
        f"/api/v1/projects/{slug}/scans",
        json={
            "data_source_id": data_source_resp.json()["id"],
            "name": "Production scan",
            "base_query": "SELECT 1",
            "distribution_drift_fields": distribution_drift_fields,
        },
    )
    assert scan_resp.status_code == 201
    return uuid.UUID(scan_resp.json()["id"])


async def _add(*rows: object) -> None:
    async with TestSessionLocal() as session:
        session.add_all(list(rows))
        await session.commit()


async def _readiness(client: AsyncClient, slug: str) -> dict[str, bool]:
    resp = await client.get(f"/api/v1/projects/{slug}/monitors-summary")
    assert resp.status_code == 200
    return resp.json()["scope_readiness"]
