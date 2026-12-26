"""The SQL metric preview reads whole, closed buckets only."""

import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient

from tripl.core.bucketing import floor_to_bucket
from tripl.core.intervals import get_interval
from tripl.models.domain_enums import ScanInterval
from tripl.models.scan_config import ScanConfig
from tripl.services.metrics import metric_preview_service
from tripl.tests.conftest import TestSessionLocal


@pytest.mark.parametrize("interval", [member.value for member in ScanInterval])
async def test_preview_window_sits_on_bucket_boundaries(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, interval: str
) -> None:
    project = await client.post(
        "/api/v1/projects", json={"name": "Window", "slug": "sql-window", "description": ""}
    )
    assert project.status_code == 201, project.text
    source = await client.post(
        "/api/v1/data-sources",
        json={
            "name": "Window CH",
            "db_type": "clickhouse",
            "host": "localhost",
            "port": 8123,
            "database_name": "test_db",
        },
    )
    assert source.status_code == 201, source.text
    async with TestSessionLocal() as session:
        session.add(
            ScanConfig(
                project_id=uuid.UUID(project.json()["id"]),
                data_source_id=uuid.UUID(source.json()["id"]),
                name="binding",
                base_query="SELECT 1",
            )
        )
        await session.commit()

    window: dict[str, datetime] = {}

    def _run(*_args: object, **kwargs: object) -> tuple[list[str], list[tuple[object, ...]]]:
        window.update(time_from=kwargs["time_from"], time_to=kwargs["time_to"])  # type: ignore[arg-type]
        return ["ts", "value"], []

    monkeypatch.setattr(metric_preview_service, "_run_preview_query", _run)
    before = datetime.now(UTC)
    resp = await client.post(
        "/api/v1/projects/sql-window/metrics/preview",
        json={
            "data_source_id": source.json()["id"],
            "sql": "SELECT ts, count(*) AS value FROM orders GROUP BY ts",
            "time_column": "ts",
            "interval": interval,
        },
    )
    after = datetime.now(UTC)

    assert resp.status_code == 200, resp.text
    assert resp.json()["error"] is None
    assert window["time_to"] in {
        floor_to_bucket(before, interval),
        floor_to_bucket(after, interval),
    }
    assert window["time_to"] - window["time_from"] == 50 * get_interval(interval).delta
