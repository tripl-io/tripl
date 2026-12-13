"""GET /projects/{slug}/releases and /releases/scorecard."""

import pytest
from httpx import AsyncClient

from tripl.tests.test_branch_context_main_and_read_only import _signed_in_as
from tripl.tests.test_plan_branches import _seed_plan
from tripl.tests.test_release_scorecard_service import (
    GO_LIVE_HOUR,
    HOURS,
    seed_branch,
    seed_event_counts,
    seed_events,
    seed_scan,
)


def _base(slug: str) -> str:
    return f"/api/v1/projects/{slug}/releases"


async def _live_project(client: AsyncClient, slug: str, names: list[str]) -> dict:
    await _seed_plan(client, slug)
    ids = await seed_events(client, slug, names)
    scan = await seed_scan(
        slug, "ios", versions={"6.20.0": (0, HOURS, 1000), "6.21.0": (GO_LIVE_HOUR, HOURS, 500)}
    )
    return {"ids": ids, "scan": scan}


@pytest.mark.asyncio
async def test_list_groups_spellings_of_one_release_and_orders_newest_first(
    client: AsyncClient,
) -> None:
    slug = "rel-list"
    seeded = await _live_project(client, slug, ["a", "b", "c"])
    ids = seeded["ids"]
    await seed_branch(client, slug, "one", target="6.21", scope=[ids["a"], ids["b"]])
    await seed_branch(client, slug, "two", target="v6.21.0", scope=[ids["b"], ids["c"]])
    await seed_branch(client, slug, "next", target="6.22.0", scope=None, status="draft")
    await seed_branch(client, slug, "none", target=None, scope=None, status="draft")
    await seed_branch(client, slug, "shelved", target="6.30.0", scope=None, status="closed")

    resp = await client.get(_base(slug))

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 2
    first, second = body["items"]
    assert second["version"] in {"6.21", "v6.21.0"}
    assert (second["branch_count"], second["event_count"], second["status"]) == (2, 3, "live")
    assert second["live_since"] is not None
    assert (first["version"], first["branch_count"], first["event_count"]) == ("6.22.0", 1, 0)
    assert first["status"] == "not_seen"


@pytest.mark.asyncio
async def test_scorecard_by_version_merges_branches_that_spell_it_differently(
    client: AsyncClient,
) -> None:
    slug = "rel-card"
    seeded = await _live_project(client, slug, ["a", "b"])
    ids = seeded["ids"]
    await seed_event_counts(seeded["scan"], ids["a"], {"6.21.0": 3})
    await seed_branch(client, slug, "one", target="6.21", scope=[ids["a"]])
    await seed_branch(client, slug, "two", target="6.21.0", scope=[ids["b"]])

    resp = await client.get(_base(slug) + "/scorecard", params={"version": "6.21.0"})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "live"
    assert body["markdown"] is None
    assert len(body["branches"]) == 2
    verdicts = {e["name"]: e["verdict"] for e in body["events"]}
    assert verdicts == {"a": "arrived", "b": "missing"}
    assert body["totals"]["missing"] == 1
    assert body["totals"]["arrived"] == 1


@pytest.mark.asyncio
async def test_branch_id_narrows_the_scorecard_and_supplies_the_version(
    client: AsyncClient,
) -> None:
    slug = "rel-branch"
    seeded = await _live_project(client, slug, ["a", "b"])
    ids = seeded["ids"]
    one = await seed_branch(client, slug, "one", target="6.21.0", scope=[ids["a"]])
    await seed_branch(client, slug, "two", target="6.21.0", scope=[ids["b"]])

    resp = await client.get(_base(slug) + "/scorecard", params={"branch_id": str(one)})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["version"] == "6.21.0"
    assert [b["id"] for b in body["branches"]] == [str(one)]
    assert [e["name"] for e in body["events"]] == ["a"]


@pytest.mark.asyncio
async def test_scorecard_needs_a_version_or_a_branch_with_one(client: AsyncClient) -> None:
    slug = "rel-422"
    await _seed_plan(client, slug)
    no_target = await seed_branch(client, slug, "none", target=None, scope=None, status="draft")

    bare = await client.get(_base(slug) + "/scorecard")
    unset = await client.get(_base(slug) + "/scorecard", params={"branch_id": str(no_target)})
    missing = await client.get(
        _base(slug) + "/scorecard", params={"branch_id": "00000000-0000-0000-0000-000000000000"}
    )

    assert bare.status_code == 422
    assert unset.status_code == 422
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_version_with_plus_survives_the_query_string(client: AsyncClient) -> None:
    slug = "rel-plus"
    await _live_project(client, slug, ["a"])

    resp = await client.get(_base(slug) + "/scorecard", params={"version": "6.21.0+456"})

    assert resp.status_code == 200
    assert resp.json()["version"] == "6.21.0+456"
    assert resp.json()["status"] == "live"


@pytest.mark.asyncio
async def test_markdown_escapes_user_text(client: AsyncClient) -> None:
    slug = "rel-md"
    seeded = await _live_project(client, slug, ["*bold*_name", "[x](http://evil)"])
    ids = seeded["ids"]
    await seed_branch(
        client, slug, "ship", target="6.21.0", scope=[ids["*bold*_name"], ids["[x](http://evil)"]]
    )

    resp = await client.get(
        _base(slug) + "/scorecard", params={"version": "6.21.0", "format": "markdown"}
    )

    assert resp.status_code == 200, resp.text
    text = resp.json()["markdown"]
    assert text.startswith("# Release 6\\.21\\.0")
    assert "**track / \\*bold\\*\\_name**" in text
    assert "\\[x\\]\\(http\\://evil\\)" in text
    assert "[x](http://evil)" not in text
    assert "## Missing" in text
    # The JSON part is still complete.
    assert resp.json()["totals"]["missing"] == 2


@pytest.mark.asyncio
async def test_unknown_format_is_422(client: AsyncClient) -> None:
    await _seed_plan(client, "rel-fmt")

    resp = await client.get(
        _base("rel-fmt") + "/scorecard", params={"version": "1", "format": "xml"}
    )

    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_a_viewer_can_read_releases(client: AsyncClient) -> None:
    slug = "rel-viewer"
    await _live_project(client, slug, ["a"])

    async with _signed_in_as("viewer", client, slug) as (viewer, _headers):
        listing = await viewer.get(_base(slug))
        card = await viewer.get(_base(slug) + "/scorecard", params={"version": "6.21.0"})

    assert listing.status_code == 200
    assert card.status_code == 200


@pytest.mark.asyncio
async def test_other_projects_are_not_readable(client: AsyncClient) -> None:
    resp = await client.get(_base("no-such-project"))

    assert resp.status_code == 404
