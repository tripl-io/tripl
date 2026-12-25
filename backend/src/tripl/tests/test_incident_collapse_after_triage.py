"""A hidden project_total signal must not take its incident's children with it.

The collapsed signal list folds the child scopes under their project_total
parent. Mute is keyed by scope and ``expected`` by signal, so hiding the parent
hides no child, and the collapse has to run over what triage left.
"""

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient

from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_active_signals_incidents import (
    _anomaly,
    _make_project_with_scan,
    _metric_rows,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "extra"),
    [("mute", {"duration": "24h"}), ("expected", {})],
    ids=["muted", "expected"],
)
async def test_hidden_parent_leaves_children_in_the_collapsed_list(
    client: AsyncClient, action: str, extra: dict[str, str]
) -> None:
    slug = f"collapse-{action}"
    event_type_id, event_id, scan_config_id = await _make_project_with_scan(client, slug)
    bucket = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=1)
    async with TestSessionLocal() as session:
        session.add_all(_metric_rows(scan_config_id, event_type_id, event_id, bucket))
        session.add(_anomaly(scan_config_id, "project_total", scan_config_id, bucket))
        session.add(
            _anomaly(
                scan_config_id, "event_type", event_type_id, bucket, event_type_id=event_type_id
            )
        )
        session.add(
            _anomaly(
                scan_config_id,
                "event",
                event_id,
                bucket,
                event_id=event_id,
                event_type_id=event_type_id,
            )
        )
        await session.commit()
    base = f"/api/v1/projects/{slug}/anomalies/signals"

    async def listed() -> tuple[list[str], list[str]]:
        collapsed = await client.get(base)
        filtered = await client.post(f"{base}/query", json={"event_ids": [event_id]})
        assert collapsed.status_code == 200, collapsed.text
        assert filtered.status_code == 200, filtered.text
        rows = collapsed.json() + filtered.json()
        assert not any(row["incident_child"] for row in rows)
        return (
            sorted(row["scope_type"] for row in collapsed.json()),
            sorted(row["scope_type"] for row in filtered.json()),
        )

    assert await listed() == (["project_total"], ["project_total"])

    response = await client.post(
        f"{base}/{action}",
        json={
            "scan_config_id": scan_config_id,
            "scope_type": "project_total",
            "scope_ref": scan_config_id,
            "bucket": bucket.isoformat(),
            **extra,
        },
    )
    assert response.is_success, response.text

    assert await listed() == (["event_type"], ["event", "event_type"])
