"""``POST /metrics/fact-preview`` opens only a credential the project may use."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient

from tripl.models.data_source import DataSource
from tripl.services import metric_preview_service
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_fact_table_authoring import (
    _bind_data_source,
    _create_data_source,
    _create_fact_table,
    _create_project,
    _metrics_url,
)


async def _scanned_elsewhere(client: AsyncClient, data_source: dict) -> None:
    other = await _create_project(client, suffix="-b")
    await _bind_data_source(other, data_source)


async def _owned_elsewhere(client: AsyncClient, data_source: dict) -> None:
    other = await _create_project(client, suffix="-b")
    async with TestSessionLocal() as session:
        row = await session.get(DataSource, uuid.UUID(data_source["id"]))
        assert row is not None
        row.project_id = uuid.UUID(other["id"])
        await session.commit()


@pytest.mark.parametrize("claim", [_scanned_elsewhere, _owned_elsewhere])
async def test_fact_preview_refuses_a_source_that_left_the_projects_scope(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, claim
) -> None:
    project = await _create_project(client)
    data_source = await _create_data_source(client)
    fact_table = await _create_fact_table(
        client, project["slug"], name="orders", data_source_id=data_source["id"]
    )
    await claim(client, data_source)

    def _never(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("the warehouse adapter must not be reached")

    monkeypatch.setattr(metric_preview_service, "_run_preview_query", _never)

    resp = await client.post(
        f"{_metrics_url(project['slug'])}/fact-preview",
        json={"fact_table_id": fact_table["id"], "aggregation": "count"},
    )

    assert resp.status_code == 404, resp.text
    assert resp.json()["detail"] == "Data source is not available in this project."
