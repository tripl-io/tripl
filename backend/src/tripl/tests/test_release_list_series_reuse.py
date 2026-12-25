"""The release list loads each scan's version series once, with unchanged results."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient

from tripl.models.scan_config import ScanConfig
from tripl.services import release_scan_view, release_scorecard_service
from tripl.tests._project_ids import project_id_by_slug
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_plan_branches import _seed_plan
from tripl.tests.test_release_scorecard_service import (
    HOURS,
    seed_branch,
    seed_events,
    seed_scan,
)

_TARGETS = ["6.19.0", "6.20.0", "6.21.0", "6.22.0", "6.23.0-beta.1", "7.0.0"]


@pytest.mark.asyncio
async def test_one_series_load_per_scan_gives_the_same_states(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    slug = "rsc-reuse"
    await _seed_plan(client, slug)
    ids = await seed_events(client, slug, ["a"])
    versions = {
        "6.19.0": (0, 10, 1000),
        "6.20.0": (5, HOURS, 1000),
        "6.21.0": (30, HOURS, 500),
        "6.22.0": (HOURS - 3, HOURS, 10),
        "6.23.0-beta.1": (40, HOURS, 50),
    }
    scans = [await seed_scan(slug, name, versions=versions) for name in ("ios", "android")]
    for target in _TARGETS:
        await seed_branch(client, slug, f"v{target}", target=target, scope=[ids["a"]])
    project_id = await project_id_by_slug(slug)

    loads: list[uuid.UUID] = []
    original = release_scan_view.load_project_version_rows

    async def counting(session: Any, **kwargs: Any) -> Any:
        loads.append(kwargs["scan_config_id"])
        return await original(session, **kwargs)

    monkeypatch.setattr(release_scan_view, "load_project_version_rows", counting)
    async with TestSessionLocal() as session:
        listing = await release_scorecard_service.list_releases(session, project_id)

    assert sorted(loads) == sorted(scans)
    async with TestSessionLocal() as session:
        config = await session.get(ScanConfig, scans[0])
        assert config is not None
        shared = await release_scan_view.ScanView(session, project_id, config).states(_TARGETS)
        for target in _TARGETS:
            alone = release_scan_view.ScanView(session, project_id, config)
            assert shared[target] == await alone.state(target), target
        for item in listing.items:
            card = await release_scorecard_service.build_scorecard(
                session, project_id, version=item.version
            )
            assert (item.status, item.live_since) == (card.status, card.live_since)
    assert {i.version for i in listing.items} == set(_TARGETS)
