"""The merge saves which main events it added or changed, tracker or not."""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.plan_branch import PlanBranch
from tripl.services.plan.plan_branch_merge_service import scope_event_ids
from tripl.tests._plan_branches import _approve_and_merge, _create_branch, _seed_plan
from tripl.tests.conftest import TestSessionLocal


def _event(name: str, *, type_name: str = "track", status: str = "active", desc: str = "") -> dict:
    return {
        "id": str(uuid.uuid4()),
        "name": name,
        "event_type_name": type_name,
        "status": status,
        "description": desc,
    }


def test_scope_lists_added_and_changed_events_in_a_stable_order() -> None:
    kept = _event("kept")
    changed_base = _event("changed", desc="old")
    base = {"events": [kept, changed_base]}
    branch = {
        "events": [
            kept,
            {**changed_base, "description": "new"},
            _event("added"),
        ]
    }
    post = {
        "events": [
            {**kept, "id": "k"},
            {**changed_base, "id": "c"},
            {"name": "added", "event_type_name": "track", "id": "a"},
        ]
    }

    assert scope_event_ids(base, branch, post) == ["a", "c"]


def test_scope_is_empty_when_nothing_is_touched_and_skips_unresolved() -> None:
    kept = _event("kept")
    assert scope_event_ids({"events": [kept]}, {"events": [kept]}, {"events": [kept]}) == []
    # Added on the branch but absent from main after the merge: not listed.
    assert scope_event_ids({"events": []}, {"events": [_event("ghost")]}, {"events": []}) == []


def test_same_name_under_two_types_is_two_events() -> None:
    base = {"events": []}
    branch = {"events": [_event("login", type_name="a"), _event("login", type_name="b")]}
    post = {
        "events": [
            {"id": "1", "name": "login", "event_type_name": "a"},
            {"id": "2", "name": "login", "event_type_name": "b"},
        ]
    }

    assert scope_event_ids(base, branch, post) == ["1", "2"]


async def _scope(branch_id: str) -> list[str] | None:
    async with TestSessionLocal() as session:
        branch = await session.scalar(
            select(PlanBranch).where(PlanBranch.id == uuid.UUID(branch_id))
        )
        assert branch is not None
        return branch.scope_event_ids


@pytest.mark.asyncio
async def test_merge_saves_the_event_ids_without_a_tracker(client: AsyncClient) -> None:
    await _seed_plan(client, "scope-merge")
    branch_id = await _create_branch(client, "scope-merge")
    types = await client.get(f"/api/v1/projects/scope-merge/event-types?branch={branch_id}")
    type_id = next(t["id"] for t in types.json() if t["name"] == "track")
    created = await client.post(
        f"/api/v1/projects/scope-merge/events?branch={branch_id}",
        json={"event_type_id": type_id, "name": "checkout:started"},
    )
    assert created.status_code == 201
    assert await _scope(branch_id) is None

    merged = await _approve_and_merge(client, "scope-merge", branch_id)
    assert merged.status_code == 200, merged.text

    main_events = await client.get("/api/v1/projects/scope-merge/events")
    main_id = next(e["id"] for e in main_events.json()["items"] if e["name"] == "checkout:started")
    assert await _scope(branch_id) == [main_id]


@pytest.mark.asyncio
async def test_merge_that_touches_no_event_saves_an_empty_list(client: AsyncClient) -> None:
    await _seed_plan(client, "scope-empty")
    branch_id = await _create_branch(client, "scope-empty")

    merged = await _approve_and_merge(client, "scope-empty", branch_id)
    assert merged.status_code == 200, merged.text

    # [] means "touched nothing"; NULL would mean "unknown".
    assert await _scope(branch_id) == []


@pytest.mark.asyncio
async def test_migration_backfill_copies_ticket_event_lists_only(client: AsyncClient) -> None:
    import importlib.util
    from pathlib import Path

    from sqlalchemy import text

    from tripl.models.implementation_ticket import ImplementationTicket

    path = (
        Path(__file__).resolve().parents[3]
        / "alembic"
        / "versions"
        / "d8a0c2e4f6b9_release_target_version.py"
    )
    spec = importlib.util.spec_from_file_location("release_target_migration", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    await _seed_plan(client, "scope-backfill")
    with_ticket = uuid.UUID(await _create_branch(client, "scope-backfill", "with-ticket"))
    without = uuid.UUID(await _create_branch(client, "scope-backfill", "without"))
    event_id = str(uuid.uuid4())
    async with TestSessionLocal() as session:
        branch = await session.get(PlanBranch, with_ticket)
        assert branch is not None
        session.add(
            ImplementationTicket(
                project_id=branch.project_id, branch_id=with_ticket, event_ids=[event_id]
            )
        )
        await session.commit()
        await session.execute(text(migration.BACKFILL_SQL))
        await session.commit()
        session.expire_all()
        copied = await session.get(PlanBranch, with_ticket)
        untouched = await session.get(PlanBranch, without)
        assert copied is not None and untouched is not None
        assert copied.scope_event_ids == [event_id]
        assert untouched.scope_event_ids is None
