"""``GET /plan/export?branch=…&merge_with_main=true`` (tripl-cr5l.50).

A plan branch is a copy of main taken when it opened, so code generated from
it as it stands lacks what main gained since. With ``merge_with_main`` the
export reads the branch merged into main as main is now, the plan
``POST /plan/validate`` judges with the same parameter, and says what it did in
``merged_with_main``. The merged plan exists only as a snapshot, so the columns
the live export reads from rows (display names, descriptions, field order,
the naming rule) are read from it, and the one it lacks (``created_at``, the
tie-break between rows at one ``order``) is taken from main's rows.

Every name here is synthetic.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.plan_branch import PlanBranch
from tripl.models.plan_revision import PlanRevision
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_plan_validation import seed_validation_plan
from tripl.tests.test_plan_validation_merged import _add_event, _branch, _edit, _ids

MERGED = {"merge_with_main": "true"}


def _url(slug: str) -> str:
    return f"/api/v1/projects/{slug}/plan/export"


async def _export(
    client: AsyncClient,
    slug: str,
    branch_id: uuid.UUID | None = None,
    *,
    merged: bool = True,
    export_format: str = "codegen_model",
) -> dict[str, Any]:
    params: dict[str, str] = {"format": export_format}
    if branch_id is not None:
        params["branch"] = str(branch_id)
    if merged:
        params.update(MERGED)
    resp = await client.get(_url(slug), params=params)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, dict)
    return body


def _events(model: dict[str, Any], event_type: str = "se") -> list[str]:
    (found,) = [et for et in model["event_types"] if et["name"] == event_type]
    return [ev["identity"] for ev in found["events"]]


async def _latest_revision(project_id: uuid.UUID) -> str:
    async with TestSessionLocal() as session:
        found = await session.scalar(
            select(PlanRevision.id)
            .where(PlanRevision.project_id == project_id)
            .order_by(PlanRevision.created_at.desc(), PlanRevision.id.desc())
            .limit(1)
        )
    assert found is not None
    return str(found)


@pytest.mark.asyncio
async def test_an_event_main_added_after_the_branch_opened_is_exported(
    client: AsyncClient,
) -> None:
    s = await seed_validation_plan(client, "pxm-added")
    branch_id = await _branch(client, s.slug)
    project_id, main_id = await _ids(s.slug)
    await _add_event(project_id, main_id, "shop:cart:open")

    as_is = await _export(client, s.slug, branch_id, merged=False)
    assert "shop:cart:open" not in _events(as_is)
    # Not asked: the key is left out, so the export is what it was before the parameter.
    assert "merged_with_main" not in as_is

    merged = await _export(client, s.slug, branch_id)
    assert "shop:cart:open" in _events(merged)
    report = merged["merged_with_main"]
    assert (report["used"], report["unavailable"], report["behind_main"]) == (True, None, True)
    assert report["conflicts"] == []
    assert isinstance(report["main_hash"], str) and len(report["main_hash"]) == 64
    # Still the branch's export, of a plan standing on current main.
    assert merged["branch"] == "feature" and merged["branch_id"] == str(branch_id)
    assert merged["revision"] == await _latest_revision(project_id)
    assert merged["plan_hash"] != as_is["plan_hash"]
    # Columns the snapshot carries, and the naming rule it does not.
    (se,) = merged["event_types"]
    assert se["display_name"] == "Structured"
    assert se["name_rule"] == "{category}:{action}:{label}"
    assert [fd["display_name"] for fd in se["fields"]] == [
        fd["display_name"] for fd in as_is["event_types"][0]["fields"]
    ]
    action = {fd["name"]: fd["values"] for fd in se["fields"]}["action"]
    assert sorted(action) == ["cart", "item_hat", "open"]

    bundle = await _export(client, s.slug, branch_id, export_format="jsonschema")
    assert "se/shop:cart:open" in bundle["schemas"]
    assert bundle["merged_with_main"]["used"] is True


@pytest.mark.asyncio
async def test_an_unchanged_branch_exports_exactly_what_main_does(client: AsyncClient) -> None:
    """Every column the live export reads, read back from the merged snapshot."""
    resp = await client.post("/api/v1/projects/demo")
    assert resp.status_code == 202, resp.text
    slug = resp.json()["slug"]
    branch_id = await _branch(client, slug)
    for export_format in ("codegen_model", "jsonschema"):
        main = await _export(client, slug, merged=False, export_format=export_format)
        merged = await _export(client, slug, branch_id, export_format=export_format)
        assert merged["merged_with_main"]["used"] is True
        assert merged["merged_with_main"]["behind_main"] is False
        for key in ("event_types", "variables", "schemas"):
            assert merged.get(key) == main.get(key), key
        assert merged["plan_hash"] == main["plan_hash"]


@pytest.mark.asyncio
async def test_rows_tied_on_order_keep_mains_order(client: AsyncClient) -> None:
    """``created_at`` is not in a snapshot: it is taken from main's rows.

    Two event types at one ``order``, the later-named created first: main
    lists them by creation, and so must the merged export, or its plan_hash
    would differ from main's for the same content.
    """
    s = await seed_validation_plan(client, "pxm-order")
    base = f"/api/v1/projects/{s.slug}/event-types"
    for name in ("zz_first", "aa_second"):
        created = await client.post(base, json={"name": name, "display_name": name})
        assert created.status_code == 201, created.text
    _project_id, main_id = await _ids(s.slug)
    async with TestSessionLocal() as session, session.begin():
        for name, day in (("se", 1), ("zz_first", 2), ("aa_second", 3)):
            row = await session.scalar(
                select(EventType).where(EventType.branch_id == main_id, EventType.name == name)
            )
            assert row is not None
            row.order = 0
            row.created_at = datetime(2026, 1, day, tzinfo=UTC)
        for day, event_id in enumerate(s.events.values(), start=1):
            event = await session.get(Event, event_id)
            assert event is not None
            event.order = 0
            # Ids, the next tie-break, would order them another way.
            event.created_at = datetime(2026, 2, 4 - day, tzinfo=UTC)
    branch_id = await _branch(client, s.slug)

    main = await _export(client, s.slug, merged=False)
    merged = await _export(client, s.slug, branch_id)
    assert [et["name"] for et in main["event_types"]] == ["se", "zz_first", "aa_second"]
    assert [et["name"] for et in merged["event_types"]] == ["se", "zz_first", "aa_second"]
    assert _events(main) == list(reversed(s.events))
    assert _events(merged) == _events(main)
    assert merged["plan_hash"] == main["plan_hash"]


@pytest.mark.asyncio
async def test_rows_only_the_branch_holds_sort_after_mains_at_one_order(
    client: AsyncClient,
) -> None:
    """A row main does not hold yet has no main ``created_at``: it goes after main's.

    The branch's own type is named to sort first and its event is the newest
    row, so neither a name nor its own ``created_at`` would place it last.
    """
    s = await seed_validation_plan(client, "pxm-new-rows")
    base = f"/api/v1/projects/{s.slug}/event-types"
    created = await client.post(base, json={"name": "zz_main", "display_name": "zz_main"})
    assert created.status_code == 201, created.text
    project_id, main_id = await _ids(s.slug)
    async with TestSessionLocal() as session, session.begin():
        for name, day in (("se", 1), ("zz_main", 2)):
            row = await session.scalar(
                select(EventType).where(EventType.branch_id == main_id, EventType.name == name)
            )
            assert row is not None
            row.order = 0
            row.created_at = datetime(2026, 1, day, tzinfo=UTC)
        for day, event_id in enumerate(s.events.values(), start=1):
            event = await session.get(Event, event_id)
            assert event is not None
            event.order = 0
            event.created_at = datetime(2026, 2, day, tzinfo=UTC)
    branch_id = await _branch(client, s.slug)
    added = await client.post(
        base, params={"branch": str(branch_id)}, json={"name": "aa_branch", "display_name": "x"}
    )
    assert added.status_code == 201, added.text
    added_event = await _add_event(project_id, branch_id, "shop:cart:open")
    async with TestSessionLocal() as session, session.begin():
        row = await session.scalar(
            select(EventType).where(EventType.branch_id == branch_id, EventType.name == "aa_branch")
        )
        event = await session.get(Event, added_event)
        assert row is not None and event is not None
        row.order = 0
        event.order = 0
        # Older than every main row: only "not on main yet" puts it last.
        row.created_at = event.created_at = datetime(2025, 1, 1, tzinfo=UTC)

    merged = await _export(client, s.slug, branch_id)
    assert merged["merged_with_main"]["used"] is True
    assert [et["name"] for et in merged["event_types"]] == ["se", "zz_main", "aa_branch"]
    assert _events(merged) == [*s.events, "shop:cart:open"]


@pytest.mark.asyncio
async def test_what_the_branch_changed_wins_and_main_fills_the_rest(client: AsyncClient) -> None:
    s = await seed_validation_plan(client, "pxm-columns")
    branch_id = await _branch(client, s.slug)
    _project_id, main_id = await _ids(s.slug)
    # Main renames the type for people and describes an event; the branch
    # describes the same event its own way.
    await _edit(EventType, main_id, {"name": "se"}, display_name="Structured events")
    await _edit(Event, main_id, {"source_name": "shop:open:tap"}, description="main's words")
    await _edit(Event, branch_id, {"source_name": "shop:open:tap"}, description="branch words")

    merged = await _export(client, s.slug, branch_id)
    (se,) = merged["event_types"]
    assert se["display_name"] == "Structured events"
    tap = next(ev for ev in se["events"] if ev["identity"] == "shop:open:tap")
    assert tap["description"] == "branch words"
    (conflict,) = merged["merged_with_main"]["conflicts"]
    assert (conflict["entity_type"], conflict["field"], conflict["taken"]) == (
        "event",
        "description",
        "branch",
    )
    assert conflict["affects_check"] is False


@pytest.mark.asyncio
async def test_main_and_an_ended_branch_are_exported_as_they_stand(client: AsyncClient) -> None:
    s = await seed_validation_plan(client, "pxm-unavailable")
    branch_id = await _branch(client, s.slug)
    project_id, main_id = await _ids(s.slug)

    plain = await _export(client, s.slug, merged=False)
    assert "merged_with_main" not in plain
    on_main = await _export(client, s.slug)
    assert on_main["merged_with_main"]["used"] is False
    assert on_main["merged_with_main"]["unavailable"] == "main"
    assert on_main["plan_hash"] == plain["plan_hash"]
    assert on_main["revision"] == plain["revision"]

    async with TestSessionLocal() as session, session.begin():
        branch = await session.get(PlanBranch, branch_id)
        assert branch is not None
        branch.status = "closed"
        base_revision = branch.base_revision_id
    await _add_event(project_id, main_id, "shop:cart:open")
    ended = await _export(client, s.slug, branch_id)
    report = ended["merged_with_main"]
    assert (report["used"], report["unavailable"]) == (False, "branch_ended")
    assert "shop:cart:open" not in _events(ended)
    # The branch's own base, as without the parameter.
    assert ended["revision"] == str(base_revision)
