"""Every signal list and the sidebar badge read one computation of "open"."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient

from tripl.core.id_chunks import IN_CHUNK_SIZE
from tripl.models.event_metric import EventMetric
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.services.metrics.metrics_insights_service import get_active_signals
from tripl.services.signals import signal_triage_service, signal_verdict_service
from tripl.tests._signal_projects import _project_with_scan
from tripl.tests._sql_capture import captured_sql
from tripl.tests.conftest import TestSessionLocal

_NOW_BUCKET = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
# Far outside every freshness window: only a live scan keeps this outage open.
_ONSET = _NOW_BUCKET - timedelta(days=5)


async def _seed_outage(client: AsyncClient, slug: str, scope: str) -> dict[str, str]:
    """``scope`` went silent at ``_ONSET``; one unrelated event still collects."""
    ids = await _project_with_scan(client, slug)
    live_event = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={"event_type_id": ids["event_type_id"], "name": "Alive", "status": "implemented"},
    )
    assert live_event.status_code == 201, live_event.text
    scan_id = uuid.UUID(ids["scan_config_id"])
    event_type_id = uuid.UUID(ids["event_type_id"])
    event_id = uuid.UUID(ids["event_id"])
    scope_ref = {
        "project_total": ids["scan_config_id"],
        "event_type": ids["event_type_id"],
        "event": ids["event_id"],
    }[scope]
    async with TestSessionLocal() as session:
        session.add_all(
            [
                EventMetric(
                    scan_config_id=scan_id, event_type_id=event_type_id, bucket=_ONSET, count=42
                ),
                EventMetric(scan_config_id=scan_id, event_id=event_id, bucket=_ONSET, count=42),
                EventMetric(
                    scan_config_id=scan_id,
                    event_id=uuid.UUID(live_event.json()["id"]),
                    bucket=_NOW_BUCKET,
                    count=42,
                ),
                MetricAnomaly(
                    scan_config_id=scan_id,
                    scope_type=scope,
                    scope_ref=scope_ref,
                    event_id=event_id if scope == "event" else None,
                    event_type_id=event_type_id if scope == "event_type" else None,
                    bucket=_ONSET,
                    actual_count=0,
                    expected_count=40,
                    stddev=2,
                    z_score=-20,
                    direction="drop",
                ),
            ]
        )
        await session.commit()
    return ids


@pytest.mark.parametrize("scope", ["project_total", "event_type", "event"])
async def test_an_outage_is_open_in_every_view_while_its_scan_collects_anything(
    client: AsyncClient, scope: str
) -> None:
    slug = f"outage-views-{scope.replace('_', '-')}"
    ids = await _seed_outage(client, slug, scope)
    silent_event = [uuid.UUID(ids["event_id"])]

    async with TestSessionLocal() as session:
        views = {
            "expanded": await get_active_signals(session, slug, expanded=True),
            "filtered": await get_active_signals(session, slug, event_ids=silent_event),
            "expanded, filtered": await get_active_signals(
                session, slug, event_ids=silent_event, expanded=True
            ),
        }
        if scope != "event":  # the collapsed list carries no event scope
            views["collapsed"] = await get_active_signals(session, slug)
    summary = (await client.get(f"/api/v1/projects/{slug}")).json()["summary"]

    assert {name: [signal.scope_type for signal in rows] for name, rows in views.items()} == {
        name: [scope] for name in views
    }
    assert summary["monitoring_signal_count"] == 1


@pytest.mark.parametrize(
    "positions",
    [
        pytest.param((-1,), id="once"),
        pytest.param((0, 1), id="repeated-in-one-chunk"),
        pytest.param((0, -1), id="repeated-in-two-chunks"),
        pytest.param((0, IN_CHUNK_SIZE, -1), id="repeated-in-every-chunk"),
    ],
)
async def test_a_long_event_filter_is_read_in_bounded_chunks(
    client: AsyncClient, positions: tuple[int, ...]
) -> None:
    slug = "signals-long-filter"
    ids = await _seed_outage(client, slug, "event")
    wanted = [uuid.uuid4() for _ in range(2 * IN_CHUNK_SIZE + 1)]
    for position in positions:
        wanted[position] = uuid.UUID(ids["event_id"])

    with captured_sql() as statements:
        async with TestSessionLocal() as session:
            signals = await get_active_signals(session, slug, event_ids=wanted)

    assert [signal.scope_ref for signal in signals] == [ids["event_id"]]
    assert max(statement.count("?") for statement in statements) <= IN_CHUNK_SIZE + 10


async def test_a_verdict_response_reads_the_triage_rows_once(client: AsyncClient) -> None:
    ids = await _project_with_scan(client, "verdict-one-read")
    key = signal_triage_service.signal_key(
        uuid.UUID(ids["scan_config_id"]), "event", ids["event_id"], _NOW_BUCKET
    )

    with captured_sql() as statements:
        async with TestSessionLocal() as session:
            await signal_verdict_service.verdict_state(session, uuid.UUID(ids["project_id"]), key)

    assert sum("FROM signal_triage" in statement for statement in statements) == 1
