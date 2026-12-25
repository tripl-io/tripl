"""Deleting thousands of events keeps every statement under the bind parameter cap."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import event as sa_event
from sqlalchemy import select

from tripl.models.event import Event
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.services._id_chunks import IN_CHUNK_SIZE
from tripl.tests.conftest import TestSessionLocal, engine
from tripl.tests.test_event_delete_references import _anomaly, _branch, _Fixture, _seed_project

_EVENTS = IN_CHUNK_SIZE + 200
# What the delete's own reads, cleanups and deletes touch.
_TABLES = (
    "FROM events",
    "FROM metric_anomalies",
    "FROM metric_breakdown_anomalies",
    "FROM metric_baselines",
    "FROM release_regressions",
    "FROM anomaly_scope_overrides",
    "FROM chart_annotations",
    "FROM event_photo_comments",
)


async def _add_events(fx: _Fixture, branch_id: uuid.UUID) -> list[uuid.UUID]:
    ids = [uuid.uuid4() for _ in range(_EVENTS)]
    async with TestSessionLocal() as session, session.begin():
        session.add_all(
            Event(
                id=event_id,
                project_id=fx.project_id,
                branch_id=branch_id,
                event_type_id=fx.doomed_event_type_id,
                name=f"e{index}",
                source_name=f"e{index}-{branch_id}",
                order=index,
                status="in_review",
            )
            for index, event_id in enumerate(ids)
        )
        await session.flush()
        for event_id in (ids[0], ids[-1]):
            session.add(
                _anomaly(
                    fx,
                    event_id=event_id,
                    scope_ref=str(event_id),
                    bucket=datetime(2026, 3, 1, tzinfo=UTC),
                )
            )
    return ids


@pytest.mark.parametrize("door", ["bulk", "bulk on a branch", "event type"])
async def test_no_statement_binds_the_whole_selection(client: AsyncClient, door: str) -> None:
    slug = f"large-delete-{door.replace(' ', '-')}"
    fx = await _seed_project(client, slug)
    branch = await _branch(client, slug, "work") if door == "bulk on a branch" else None
    ids = await _add_events(fx, uuid.UUID(branch) if branch else fx.branch_id)
    widest = 0

    def _record(_c: Any, _cur: Any, statement: str, parameters: Any, _ctx: Any, many: bool) -> None:
        nonlocal widest
        if not many and any(table in statement for table in _TABLES):
            widest = max(widest, len(parameters))

    sa_event.listen(engine.sync_engine, "before_cursor_execute", _record)
    try:
        if door == "event type":
            resp = await client.delete(
                f"/api/v1/projects/{slug}/event-types/{fx.doomed_event_type_id}"
            )
        else:
            resp = await client.post(
                f"/api/v1/projects/{slug}/events/bulk-delete",
                params={"branch": branch} if branch else None,
                json={"event_ids": [str(event_id) for event_id in ids]},
            )
    finally:
        sa_event.remove(engine.sync_engine, "before_cursor_execute", _record)

    assert resp.status_code == 204, resp.text
    # The detection deletes name each id twice, by foreign key and by scope_ref.
    assert 0 < widest <= 2 * IN_CHUNK_SIZE + 5
    async with TestSessionLocal() as session:
        assert (await session.scalars(select(Event.id).where(Event.name == "e0"))).all() == []
        assert (await session.scalars(select(MetricAnomaly.id))).all() == []


async def test_an_id_repeated_across_chunks_is_still_a_404(client: AsyncClient) -> None:
    fx = await _seed_project(client, "large-delete-repeat")
    ids = await _add_events(fx, fx.branch_id)
    resp = await client.post(
        "/api/v1/projects/large-delete-repeat/events/bulk-delete",
        json={"event_ids": [str(event_id) for event_id in [*ids, ids[0]]]},
    )
    assert resp.status_code == 404, resp.text
