"""A branch's base has one reader, and its list badge counts what its diff lists."""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient

from tripl import cache
from tripl.models.event import Event
from tripl.models.plan_branch import PlanBranch
from tripl.models.variable import Variable
from tripl.services.plan import plan_branch_update_service
from tripl.tests._branch_update import EVENT, _edit, _ids, _seed
from tripl.tests.conftest import TestSessionLocal


async def _nothing(_branch_id: str, _main_id: uuid.UUID) -> None:
    return None


async def _edited(branch_id: str, _main_id: uuid.UUID) -> None:
    await _edit(Event, branch_id, {"name": EVENT}, description="mine")


async def _renamed(branch_id: str, _main_id: uuid.UUID) -> None:
    await _edit(Variable, branch_id, {"name": "country"}, name="nation")


async def _behind(branch_id: str, main_id: uuid.UUID) -> None:
    await _edited(branch_id, main_id)
    await _edit(Event, main_id, {"name": EVENT}, title="Main's")


async def _without_a_base(branch_id: str, main_id: uuid.UUID) -> None:
    await _behind(branch_id, main_id)
    await _renamed(branch_id, main_id)
    async with TestSessionLocal() as session:
        branch = await session.get(PlanBranch, uuid.UUID(branch_id))
        assert branch is not None
        branch.base_revision_id = None
        await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "ahead", "behind"),
    [
        (_nothing, 0, False),
        (_edited, 1, False),
        (_renamed, 1, False),
        (_behind, 1, True),
        # Unpaired: the rename is its two halves beside the changed event.
        (_without_a_base, 3, False),
    ],
)
async def test_the_badge_counts_the_changes_the_diff_lists(
    client: AsyncClient,
    change: Callable[[str, uuid.UUID], Awaitable[None]],
    ahead: int,
    behind: bool,
) -> None:
    slug = f"badge{change.__name__.replace('_', '-')}"
    branch_id = await _seed(client, slug)
    _project_id, main_id = await _ids(slug)
    await change(branch_id, main_id)

    root = f"/api/v1/projects/{slug}/branches"
    listing = (await client.get(f"{root}?include_diff_counts=true")).json()
    row = next(item for item in listing["items"] if item["id"] == branch_id)
    diff = (await client.get(f"{root}/{branch_id}/diff")).json()

    listed = [entry for entry in diff["entries"] if entry["housekeeping"] is None]
    assert len(listed) - len(diff["renames"]) == row["ahead"] == ahead
    assert diff["behind_base"] is row["behind_base"] is behind
    assert listing["total"] == len(listing["items"]) == 2


def test_only_read_base_loads_a_branch_base() -> None:
    """A base read past ``read_base`` misses the defaults the merge relies on."""
    root = Path(plan_branch_update_service.__file__).resolve().parents[2]
    loads = re.compile(r"PlanRevision,\s*\w*branch\w*\.base_revision_id")
    readers = {
        path.relative_to(root).as_posix()
        for package in ("services", "worker", "api")
        for path in (root / package).rglob("*.py")
        if loads.search(path.read_text(encoding="utf-8"))
    }
    assert readers == {"services/plan/plan_branch_sides.py"}


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 2])
async def test_a_bulk_branch_write_refreshes_every_branch_it_touched(
    monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    project_id = uuid.uuid4()
    branches = [uuid.uuid4() for _ in range(count)]
    dropped: list[str] = []
    refreshed: list[uuid.UUID] = []

    async def drop(prefix: str) -> None:
        dropped.append(prefix)

    async def refresh(_session: object, *, branch_id: uuid.UUID, **_kwargs: Any) -> None:
        refreshed.append(branch_id)

    monkeypatch.setattr(cache, "delete_prefix", drop)
    monkeypatch.setattr(plan_branch_update_service, "refresh_committed_branch", refresh)
    async with TestSessionLocal() as session:
        await plan_branch_update_service.refresh_derived(session, "p", project_id, branches)

    assert dropped == [cache.prefix_event_types(project_id), cache.prefix_meta_fields(project_id)]
    assert refreshed == branches
