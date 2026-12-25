"""Deleting a data source refuses to strand metrics, and drops cached formats."""

import uuid

import pytest
from httpx import AsyncClient

from tripl import cache
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import MetricKind
from tripl.models.fact_table import FactTable
from tripl.models.metric_definition import MetricDefinition
from tripl.models.scan_config import ScanConfig
from tripl.tests.conftest import TestSessionLocal


async def _project(client: AsyncClient, slug: str) -> uuid.UUID:
    resp = await client.post(
        "/api/v1/projects", json={"name": slug, "slug": slug, "description": ""}
    )
    assert resp.status_code == 201, resp.text
    return uuid.UUID(resp.json()["id"])


async def _source(client: AsyncClient) -> uuid.UUID:
    resp = await client.post(
        "/api/v1/data-sources",
        json={
            "name": "Doomed CH",
            "db_type": "clickhouse",
            "host": "localhost",
            "port": 8123,
            "database_name": "test_db",
        },
    )
    assert resp.status_code == 201, resp.text
    return uuid.UUID(resp.json()["id"])


def _fact_table(project_id: uuid.UUID, source_id: uuid.UUID) -> FactTable:
    return FactTable(
        project_id=project_id,
        data_source_id=source_id,
        name="orders_ft",
        display_name="Orders",
        sql="SELECT ts FROM orders",
        timestamp_column="ts",
    )


def _metric(project_id: uuid.UUID, name: str, **fields: object) -> MetricDefinition:
    return MetricDefinition(project_id=project_id, name=name, display_name=name, **fields)


@pytest.mark.parametrize("reader", ["sql", "fact_column", "numerator", "denominator"])
@pytest.mark.parametrize("status", ["draft", "active", "archived"])
async def test_delete_is_refused_while_a_metric_reads_the_source(
    client: AsyncClient, reader: str, status: str
) -> None:
    await _project(client, "first")
    # The source is organization-wide: the reader sits in a second project.
    project_id = await _project(client, "second")
    source_id = await _source(client)
    async with TestSessionLocal() as session:
        if reader == "sql":
            metric = _metric(project_id, "reader", kind=MetricKind.sql, data_source_id=source_id)
        else:
            table = _fact_table(project_id, source_id)
            session.add(table)
            await session.flush()
            if reader == "fact_column":
                metric = _metric(project_id, "reader", kind=MetricKind.fact, fact_table_id=table.id)
            else:
                metric = _metric(
                    project_id,
                    "reader",
                    kind=MetricKind.fact,
                    config={reader: {"fact_table_id": str(table.id)}},
                )
        metric.status = status
        session.add(metric)
        await session.commit()

    resp = await client.delete(f"/api/v1/data-sources/{source_id}")

    assert resp.status_code == 409, resp.text
    assert "'reader'" in resp.json()["detail"]
    if reader != "sql":
        assert "'orders_ft'" in resp.json()["detail"]
    async with TestSessionLocal() as session:
        assert await session.get(DataSource, source_id) is not None


async def test_an_unread_fact_table_does_not_block(client: AsyncClient) -> None:
    project_id = await _project(client, "unread")
    source_id = await _source(client)
    async with TestSessionLocal() as session:
        session.add(_fact_table(project_id, source_id))
        await session.commit()

    resp = await client.delete(f"/api/v1/data-sources/{source_id}")

    assert resp.status_code == 204, resp.text


async def test_delete_drops_the_event_type_list_of_every_scanning_project(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_ids = [await _project(client, slug) for slug in ("one", "two")]
    source_id = await _source(client)
    async with TestSessionLocal() as session:
        session.add_all(
            ScanConfig(
                project_id=project_id,
                data_source_id=source_id,
                name=f"scan-{index}",
                base_query="SELECT 1",
            )
            for index, project_id in enumerate(project_ids)
        )
        await session.commit()

    deleted: list[str] = []

    async def _delete(*keys: str) -> None:
        deleted.extend(keys)

    monkeypatch.setattr(cache, "delete", _delete)
    resp = await client.delete(f"/api/v1/data-sources/{source_id}")

    assert resp.status_code == 204, resp.text
    assert {cache.key_event_types_list(project_id) for project_id in project_ids} <= set(deleted)
