"""One entity of each kind a doc can link to."""

import uuid
from typing import Any

from httpx import AsyncClient

from tripl.tests._docs_helpers import seed_plan
from tripl.tests._docs_sharing_helpers import (
    crew,  # noqa: F401 - the fixture
)


async def _ok(resp: Any, *codes: int) -> Any:
    assert resp.status_code in (codes or (200, 201)), resp.text
    return resp.json() if resp.content else None


async def seed_entities(client: AsyncClient, slug: str) -> dict[str, str]:
    """Plan, data source, scan, metric, variable, branch and alert rule of ``slug``."""
    base = f"/api/v1/projects/{slug}"
    ids = await seed_plan(client, slug)
    source = await _ok(
        await client.post(
            "/api/v1/data-sources",
            json={
                "name": f"{slug}-warehouse",
                "db_type": "clickhouse",
                "host": "localhost",
                "port": 1,
                "database_name": "analytics",
                "username": "default",
                "password": "synthetic-secret",
            },
        )
    )
    scan = await _ok(
        await client.post(
            f"{base}/scans",
            json={"data_source_id": source["id"], "name": "nightly scan", "base_query": "SELECT 1"},
        )
    )
    metric = await _ok(
        await client.post(
            f"{base}/metrics",
            json={
                "kind": "sql",
                "name": "weekly_revenue",
                "display_name": "Weekly revenue",
                "data_source_id": source["id"],
                "interval": "1d",
                "config": {"metric_sql": "SELECT 1 AS value, now() AS t", "time_column": "t"},
            },
        )
    )
    variable = await _ok(await client.post(f"{base}/properties", json={"name": "plan_tier"}))
    branch = await _ok(await client.post(f"{base}/branches", json={"name": "feature-onboarding"}))
    destination = await _ok(
        await client.post(
            f"{base}/alert-destinations",
            json={
                "type": "slack",
                "name": "Growth alerts",
                "webhook_url": f"https://hooks.slack.com/services/T1/B1/{uuid.uuid4().hex[:8]}",
            },
        )
    )
    rule = await _ok(
        await client.post(
            f"{base}/alert-destinations/{destination['id']}/rules", json={"name": "Checkout drop"}
        )
    )
    return {
        **ids,
        "data_source_id": source["id"],
        "data_source": source["name"],
        "scan_id": scan["id"],
        "metric_id": metric["id"],
        "variable_id": variable["id"],
        "branch_id": branch["id"],
        "rule_id": rule["id"],
    }
