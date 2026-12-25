"""The rail collapses an incident before LIMIT, not after.

A large incident has far more child anomalies than the rail has slots. Children
must be left out by the query, so the parent is always listed and the slots
they would have taken go to older items.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient

from tripl.models.metric_anomaly import MetricAnomaly
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_active_signals_incidents import _make_project_with_scan


def _row(
    scan_config_id: str,
    scope_type: str,
    bucket: datetime,
    *,
    direction: str,
    actual: int,
    row_id: uuid.UUID | None = None,
) -> MetricAnomaly:
    return MetricAnomaly(
        id=row_id or uuid.uuid4(),
        scan_config_id=uuid.UUID(scan_config_id),
        scope_type=scope_type,
        scope_ref=scan_config_id if scope_type == "project_total" else str(uuid.uuid4()),
        bucket=bucket,
        actual_count=actual,
        expected_count=100,
        stddev=10,
        z_score=9,
        direction=direction,
        created_at=bucket,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("direction", ["spike", "drop"])
@pytest.mark.parametrize("child_scope", ["event_type", "event"])
async def test_fan_out_larger_than_the_limit(
    client: AsyncClient, child_scope: str, direction: str
) -> None:
    slug = f"rail-{child_scope.replace('_', '-')}-{direction}"
    _, _, scan_config_id = await _make_project_with_scan(client, slug)
    at = datetime.now(UTC) - timedelta(hours=1)
    other = "drop" if direction == "spike" else "spike"
    async with TestSessionLocal() as session:
        # The lowest id sorts last within the bucket.
        session.add(
            _row(
                scan_config_id,
                "project_total",
                at,
                direction=direction,
                actual=1,
                row_id=uuid.UUID(int=1),
            )
        )
        for _ in range(30):
            session.add(_row(scan_config_id, child_scope, at, direction=direction, actual=2))
        # Not part of that incident: the other direction, and an older bucket.
        session.add(_row(scan_config_id, child_scope, at, direction=other, actual=3))
        session.add(
            _row(
                scan_config_id,
                child_scope,
                at - timedelta(hours=1),
                direction=direction,
                actual=4,
            )
        )
        await session.commit()

    response = await client.get(f"/api/v1/activity/projects/{slug}?limit=20")
    assert response.status_code == 200, response.text
    actuals = sorted(
        item["detail"].split(" actual")[0] for item in response.json() if item["type"] == "anomaly"
    )
    assert actuals == ["1", "3", "4"]
