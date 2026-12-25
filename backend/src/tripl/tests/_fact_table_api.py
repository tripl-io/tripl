"""A data source and a fact table created over HTTP."""

import uuid

from httpx import AsyncClient

import tripl.worker.app  # noqa: F401
from tripl.models.scan_config import ScanConfig
from tripl.tests.conftest import TestSessionLocal


def _fact_tables_url(slug: str) -> str:
    return f"/api/v1/projects/{slug}/fact-tables"


def _metrics_url(slug: str) -> str:
    return f"/api/v1/projects/{slug}/metrics"


async def _create_project(client: AsyncClient, *, suffix: str = "") -> dict:
    resp = await client.post(
        "/api/v1/projects",
        json={
            "name": f"Batch5 Facts{suffix}",
            "slug": f"batch5-facts{suffix}",
            "description": "",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_data_source(client: AsyncClient, *, suffix: str = "") -> dict:
    resp = await client.post(
        "/api/v1/data-sources",
        json={
            "name": f"Batch5 CH{suffix}",
            "db_type": "clickhouse",
            "host": "localhost",
            "port": 8123,
            "database_name": "test_db",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _bind_data_source(project: dict, data_source: dict, *, suffix: str = "") -> None:
    """Make the data source a member of the project the way the app defines it.

    A data source is global; membership is "the project has at least one
    ``ScanConfig`` bound to it". Seeded directly because the point of the test is
    the membership, not the scan-config API.
    """
    async with TestSessionLocal() as session:
        session.add(
            ScanConfig(
                project_id=uuid.UUID(project["id"]),
                data_source_id=uuid.UUID(data_source["id"]),
                name=f"batch5-binding{suffix}",
                base_query="SELECT 1",
            )
        )
        await session.commit()


async def _create_fact_table(
    client: AsyncClient,
    slug: str,
    *,
    name: str,
    data_source_id: str | None = None,
    row_filters: list[dict[str, str]] | None = None,
) -> dict:
    payload: dict[str, object] = {
        "name": name,
        "display_name": name,
        "sql": "SELECT created_at, amount, user_id FROM orders",
        "timestamp_column": "created_at",
        "columns": [
            {"name": "created_at", "type": "timestamp"},
            {"name": "amount", "type": "number"},
            {"name": "user_id", "type": "string"},
        ],
        "identifier_columns": ["user_id"],
        "row_filters": row_filters if row_filters is not None else [],
    }
    if data_source_id is not None:
        payload["data_source_id"] = data_source_id
    resp = await client.post(_fact_tables_url(slug), json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()
