"""A manual revision stores one committed state of main.

SQLite has no second writer to interleave, so there the test pins the isolation
level and the transaction the snapshot runs in. The interleaving itself runs on
PostgreSQL.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.schemas.plan_revision import PlanRevisionCreate
from tripl.services import plan_branch_service, plan_revision_service
from tripl.tests.conftest import TestSessionLocal, engine
from tripl.tests.test_merge_races_pg import _PgApp, pg_app  # noqa: F401
from tripl.tests.test_plan_branches import _seed_plan


@pytest.mark.asyncio
async def test_the_snapshot_reads_in_a_consistent_read_session_of_its_own(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    slug = "revision-consistent-read"
    await _seed_plan(client, slug)
    # SQLite accepts SERIALIZABLE, which stands in for PostgreSQL's level.
    monkeypatch.setattr(
        plan_branch_service,
        "_CONSISTENT_READ_ISOLATION",
        {engine.sync_engine.dialect.name: "SERIALIZABLE"},
    )
    seen: list[tuple[str | None, bool]] = []
    real = plan_revision_service.build_plan_snapshot

    async with TestSessionLocal() as request_session:

        async def spy(
            reader: AsyncSession, project_id: uuid.UUID, branch_id: uuid.UUID | None = None
        ) -> dict[str, Any]:
            connection = await reader.connection()
            assert connection.sync_connection is not None
            options = connection.sync_connection.get_execution_options()
            seen.append((options.get("isolation_level"), request_session.in_transaction()))
            return await real(reader, project_id, branch_id=branch_id)

        monkeypatch.setattr(plan_revision_service, "build_plan_snapshot", spy)
        revision = await plan_revision_service.create_revision(
            request_session, slug, PlanRevisionCreate(summary="manual")
        )

    # The request's own transaction has ended: one connection at a time.
    assert seen == [("SERIALIZABLE", False)]
    assert [event["name"] for event in revision.payload["events"]] == ["purchase:success"]


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_a_plan_write_committed_mid_snapshot_stays_out_of_all_of_it(
    pg_app: _PgApp,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, slug = pg_app.client, "pg-revision-read"
    await _seed_plan(client, slug)
    real = plan_revision_service.build_plan_snapshot

    async def add_type_and_event() -> None:
        created = await client.post(
            f"/api/v1/projects/{slug}/event-types",
            json={"name": "late", "display_name": "Late"},
        )
        assert created.status_code == 201, created.text
        event = await client.post(
            f"/api/v1/projects/{slug}/events",
            json={"event_type_id": created.json()["id"], "name": "late:event"},
        )
        assert event.status_code == 201, event.text

    first_reads: list[dict[str, Any]] = []

    async def interleaved(
        reader: AsyncSession, project_id: uuid.UUID, branch_id: uuid.UUID | None = None
    ) -> dict[str, Any]:
        first_reads.append(await real(reader, project_id, branch_id=branch_id))
        # A task of its own, so the nested requests leave this one's context alone.
        await asyncio.create_task(add_type_and_event())
        return await real(reader, project_id, branch_id=branch_id)

    monkeypatch.setattr(plan_revision_service, "build_plan_snapshot", interleaved)
    created = await client.post(f"/api/v1/projects/{slug}/revisions", json={"summary": "manual"})
    assert created.status_code == 201, created.text
    payload = created.json()["payload"]
    assert [event["name"] for event in payload["events"]] == ["purchase:success"]
    assert payload == plan_revision_service._public_snapshot_payload(first_reads[0])
