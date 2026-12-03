"""``POST /plan/validate?branch=…&merge_with_main=true`` (tripl-cr5l.49).

A plan branch is a copy of main taken when it opened. Checked as it stands it
lacks everything main gained since, so calls that are fine on main read as
errors. With ``merge_with_main`` the calls are judged against the branch
merged into main as main is now: what the branch changed from the branch,
everything else from current main, the branch's value where both changed one
field (a stored choice aside), and every such overlap reported.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from tripl.core.plan_policy import PlanPolicyContext
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.plan_branch import BranchKind, PlanBranch
from tripl.models.plan_branch_merge_resolution import PlanBranchMergeResolution
from tripl.models.plan_revision import PlanRevision
from tripl.models.project import Project
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.services import plan_validation_service
from tripl.services.plan_revision_service import build_plan_snapshot
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_plan_validation import Seeded, _se, seed_validation_plan

MERGED = {"merge_with_main": "true"}


async def _ids(slug: str) -> tuple[uuid.UUID, uuid.UUID]:
    async with TestSessionLocal() as session:
        project_id = await session.scalar(select(Project.id).where(Project.slug == slug))
        main_id = await session.scalar(
            select(PlanBranch.id).where(
                PlanBranch.project_id == project_id, PlanBranch.kind == BranchKind.main.value
            )
        )
    assert project_id is not None and main_id is not None
    return project_id, main_id


async def _branch(client: AsyncClient, slug: str, name: str = "feature") -> uuid.UUID:
    created = await client.post(f"/api/v1/projects/{slug}/branches", json={"name": name})
    assert created.status_code == 201, created.text
    return uuid.UUID(created.json()["id"])


async def _validate(
    client: AsyncClient,
    s: Seeded,
    items: list[dict[str, object]],
    branch_id: uuid.UUID | None,
    *,
    merged: bool = True,
) -> dict[str, Any]:
    params: dict[str, str] = {}
    if branch_id is not None:
        params["branch"] = str(branch_id)
    if merged:
        params.update(MERGED)
    resp = await client.post(s.url, params=params, json={"items": items})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, dict)
    return body


def _codes(body: Mapping[str, Any]) -> list[list[str]]:
    return [[f["code"] for f in item["findings"]] for item in body["items"]]


async def _type_id(branch_id: uuid.UUID, name: str = "se") -> uuid.UUID:
    async with TestSessionLocal() as session:
        found = await session.scalar(
            select(EventType.id).where(EventType.branch_id == branch_id, EventType.name == name)
        )
    assert found is not None
    return found


async def _add_event(
    project_id: uuid.UUID, branch_id: uuid.UUID, identity: str, status: str = "live"
) -> uuid.UUID:
    """An ``se`` event on ``branch_id`` with its category/action/label values."""
    type_id = await _type_id(branch_id)
    async with TestSessionLocal() as session, session.begin():
        fields = {
            fd.name: fd.id
            for fd in (
                await session.execute(
                    select(FieldDefinition).where(FieldDefinition.event_type_id == type_id)
                )
            ).scalars()
        }
        event = Event(
            id=uuid.uuid4(),
            project_id=project_id,
            branch_id=branch_id,
            event_type_id=type_id,
            name=identity,
            source_name=identity,
            status=status,
        )
        session.add(event)
        await session.flush()
        for key, value in zip(("category", "action", "label"), identity.split(":"), strict=True):
            session.add(
                EventFieldValue(event_id=event.id, field_definition_id=fields[key], value=value)
            )
    return event.id


async def _edit(model: Any, branch_id: uuid.UUID, where: dict[str, Any], **values: Any) -> None:
    async with TestSessionLocal() as session, session.begin():
        stmt = select(model).where(model.branch_id == branch_id)
        for column, value in where.items():
            stmt = stmt.where(getattr(model, column) == value)
        row = (await session.execute(stmt)).scalars().one()
        for column, value in values.items():
            setattr(row, column, value)


async def _delete(model: Any, branch_id: uuid.UUID, **where: Any) -> None:
    async with TestSessionLocal() as session, session.begin():
        stmt = select(model).where(model.branch_id == branch_id)
        for column, value in where.items():
            stmt = stmt.where(getattr(model, column) == value)
        await session.delete((await session.execute(stmt)).scalars().one())


# --- what main gained, and what the branch changed -----------------------------


@pytest.mark.asyncio
async def test_an_event_main_added_after_the_branch_opened_is_known(client: AsyncClient) -> None:
    s = await seed_validation_plan(client, "pvm-added")
    branch_id = await _branch(client, s.slug)
    project_id, main_id = await _ids(s.slug)
    added = await _add_event(project_id, main_id, "shop:cart:open")
    items = [_se("shop", "cart", "open"), _se("shop", "open", "tap")]

    snapshot = await _validate(client, s, items, branch_id, merged=False)
    assert _codes(snapshot) == [["unknown_event"], []]
    assert snapshot["plan"]["merged_with_main"] is None

    merged = await _validate(client, s, items, branch_id)
    assert _codes(merged) == [[], []]
    report = merged["plan"]["merged_with_main"]
    assert report["used"] is True
    assert report["unavailable"] is None
    assert report["behind_main"] is True
    assert report["conflicts"] == []
    assert isinstance(report["main_hash"], str) and len(report["main_hash"]) == 64
    # Not a stored revision: nothing pins this plan.
    assert merged["plan"]["revision"] is None and merged["plan"]["plan_hash"] is None
    # The branch's own event keeps the branch's id; main's addition has main's.
    assert merged["items"][0]["event_id"] == str(added)
    assert merged["items"][1]["event_id"] != str(s.events["shop:open:tap"])
    assert merged["items"][1]["event_id"] == snapshot["items"][1]["event_id"]


@pytest.mark.asyncio
async def test_a_branch_level_with_main_is_not_behind(client: AsyncClient) -> None:
    s = await seed_validation_plan(client, "pvm-level")
    branch_id = await _branch(client, s.slug)
    body = await _validate(client, s, [_se("shop", "open", "tap")], branch_id)
    assert body["plan"]["merged_with_main"]["used"] is True
    assert body["plan"]["merged_with_main"]["behind_main"] is False
    assert _codes(body) == [[]]


@pytest.mark.asyncio
async def test_what_the_branch_changed_wins_and_main_fills_the_rest(client: AsyncClient) -> None:
    s = await seed_validation_plan(client, "pvm-values")
    branch_id = await _branch(client, s.slug)
    _project_id, main_id = await _ids(s.slug)
    # Main widens the variable after the cut; the branch deletes an event,
    # which main left alone.
    await _edit(Variable, main_id, {"name": "item_kind"}, allowed_values=["hat", "cap"])
    await _delete(Event, branch_id, source_name="shop:open:swipe")
    items = [_se("shop", "item_cap", "view"), _se("shop", "open", "swipe")]

    snapshot = await _validate(client, s, items, branch_id, merged=False)
    assert _codes(snapshot) == [["value_not_allowed"], ["unknown_event"]]
    merged = await _validate(client, s, items, branch_id)
    assert _codes(merged) == [[], ["unknown_event"]]
    assert merged["plan"]["merged_with_main"]["conflicts"] == []


@pytest.mark.asyncio
async def test_a_field_both_sides_changed_takes_the_branch_and_is_reported(
    client: AsyncClient,
) -> None:
    s = await seed_validation_plan(client, "pvm-conflict")
    branch_id = await _branch(client, s.slug)
    _project_id, main_id = await _ids(s.slug)
    await _edit(Variable, main_id, {"name": "item_kind"}, allowed_values=["hat", "cap"])
    await _edit(Variable, branch_id, {"name": "item_kind"}, allowed_values=["hat", "scarf"])
    # An overlap that cannot change a verdict.
    await _edit(Variable, main_id, {"name": "item_kind"}, description="main words")
    await _edit(Variable, branch_id, {"name": "item_kind"}, description="branch words")
    items = [_se("shop", "item_scarf", "view"), _se("shop", "item_cap", "view")]

    body = await _validate(client, s, items, branch_id)
    assert _codes(body) == [[], ["value_not_allowed"]]
    conflicts = {c["field"]: c for c in body["plan"]["merged_with_main"]["conflicts"]}
    assert conflicts["allowed_values"] == {
        "entity_type": "variable",
        "name": "item_kind",
        "label": "item_kind",
        "parent": None,
        "field": "allowed_values",
        "kind": "changed_on_both",
        "taken": "branch",
        "stored_choice": False,
        "affects_check": True,
    }
    assert conflicts["description"]["affects_check"] is False

    # A choice stored on the branch (the one the merge reads) is honoured.
    async with TestSessionLocal() as session, session.begin():
        session.add(
            PlanBranchMergeResolution(
                branch_id=branch_id,
                entity_type="variable",
                entity_name="item_kind",
                field_name="allowed_values",
                choice="ours",
            )
        )
    chosen = await _validate(client, s, items, branch_id)
    assert _codes(chosen) == [["value_not_allowed"], []]
    stored = {c["field"]: c for c in chosen["plan"]["merged_with_main"]["conflicts"]}
    assert stored["allowed_values"]["taken"] == "main"
    assert stored["allowed_values"]["stored_choice"] is True


@pytest.mark.asyncio
async def test_an_event_the_branch_deleted_and_main_changed_stays_deleted(
    client: AsyncClient,
) -> None:
    s = await seed_validation_plan(client, "pvm-presence")
    branch_id = await _branch(client, s.slug)
    _project_id, main_id = await _ids(s.slug)
    await _delete(Event, branch_id, source_name="shop:open:tap")
    await _edit(Event, main_id, {"source_name": "shop:open:tap"}, description="main edit")

    body = await _validate(client, s, [_se("shop", "open", "tap")], branch_id)
    assert _codes(body) == [["unknown_event"]]
    (conflict,) = body["plan"]["merged_with_main"]["conflicts"]
    assert (conflict["entity_type"], conflict["field"], conflict["kind"]) == (
        "event",
        "@presence",
        "presence",
    )
    assert conflict["parent"] == "se" and conflict["taken"] == "branch"


@pytest.mark.asyncio
async def test_renames_on_either_side(client: AsyncClient) -> None:
    s = await seed_validation_plan(client, "pvm-renames")
    branch_id = await _branch(client, s.slug)
    _project_id, main_id = await _ids(s.slug)
    # Main renames an event (its scan identity with it) the branch left alone.
    await _edit(
        Event,
        main_id,
        {"source_name": "shop:open:swipe"},
        name="shop:open:drag",
        source_name="shop:open:drag",
    )
    items = [_se("shop", "open", "drag"), _se("shop", "open", "swipe")]
    snapshot = await _validate(client, s, items, branch_id, merged=False)
    assert _codes(snapshot) == [["unknown_event"], ["deprecated_event"]]
    merged = await _validate(client, s, items, branch_id)
    assert _codes(merged) == [["deprecated_event"], ["unknown_event"]]


@pytest.mark.asyncio
async def test_an_override_main_adds_lands_on_the_event_the_branch_renamed(
    client: AsyncClient,
) -> None:
    s = await seed_validation_plan(client, "pvm-override")
    branch_id = await _branch(client, s.slug)
    project_id, main_id = await _ids(s.slug)
    identity = "shop:item_${item_kind}:view"
    await _edit(Event, branch_id, {"source_name": identity}, name="Item viewed")
    async with TestSessionLocal() as session, session.begin():
        variable_id = await session.scalar(
            select(Variable.id).where(Variable.branch_id == main_id, Variable.name == "item_kind")
        )
        assert variable_id is not None
        session.add(
            VariableEventValueOverride(
                id=uuid.uuid4(),
                project_id=project_id,
                branch_id=main_id,
                variable_id=variable_id,
                event_id=s.events[identity],
                values=["sock"],
                required=False,
            )
        )
    items = [_se("shop", "item_sock", "view")]
    snapshot = await _validate(client, s, items, branch_id, merged=False)
    assert _codes(snapshot) == [["value_not_allowed"]]
    merged = await _validate(client, s, items, branch_id)
    assert _codes(merged) == [[]]


@pytest.mark.asyncio
async def test_an_archive_on_the_branch_is_judged_as_the_merge_lands_it(
    client: AsyncClient,
) -> None:
    """The merge never archives main's event because a branch did."""
    s = await seed_validation_plan(client, "pvm-archive")
    branch_id = await _branch(client, s.slug)
    await _edit(Event, branch_id, {"source_name": "shop:open:tap"}, status="archived")
    await _edit(Event, branch_id, {"source_name": "shop:open:swipe"}, status="live")
    items = [_se("shop", "open", "tap"), _se("shop", "open", "swipe")]

    snapshot = await _validate(client, s, items, branch_id, merged=False)
    assert _codes(snapshot) == [["deprecated_event"], []]
    merged = await _validate(client, s, items, branch_id)
    # Archived on the branch, still live after the merge; and the merge never
    # moves main's status back down the lifecycle (deprecated -> live).
    assert _codes(merged) == [[], ["deprecated_event"]]


@pytest.mark.asyncio
async def test_a_status_both_sides_changed_names_the_side_the_merge_keeps(
    client: AsyncClient,
) -> None:
    """The note says ``main`` where the merge's status rule kept main's, not the branch's."""
    s = await seed_validation_plan(client, "pvm-status")
    branch_id = await _branch(client, s.slug)
    _project_id, main_id = await _ids(s.slug)
    # Main deprecates; the branch moves the event down to implemented: main's stands.
    await _edit(Event, main_id, {"source_name": "shop:open:tap"}, status="deprecated")
    await _edit(Event, branch_id, {"source_name": "shop:open:tap"}, status="implemented")
    # Main moves a deprecated event back to implemented; the branch makes it
    # live, which ranks higher: the branch's stands.
    await _edit(Event, main_id, {"source_name": "shop:open:swipe"}, status="implemented")
    await _edit(Event, branch_id, {"source_name": "shop:open:swipe"}, status="live")
    items = [_se("shop", "open", "tap"), _se("shop", "open", "swipe")]

    body = await _validate(client, s, items, branch_id)
    assert _codes(body) == [["deprecated_event"], []]
    notes = {
        c["label"]: c
        for c in body["plan"]["merged_with_main"]["conflicts"]
        if c["field"] == "status"
    }
    assert set(notes) == {"shop:open:tap", "shop:open:swipe"}, notes
    assert notes["shop:open:tap"]["taken"] == "main"
    assert notes["shop:open:tap"]["stored_choice"] is False
    assert notes["shop:open:swipe"]["taken"] == "branch"


@pytest.mark.asyncio
async def test_a_type_main_added_keeps_its_naming_rule(client: AsyncClient) -> None:
    """A scan config binds main's type id; a type main added carries it into the merge."""
    from tripl.models.scan_config import ScanConfig

    s = await seed_validation_plan(client, "pvm-rule")
    branch_id = await _branch(client, s.slug)
    project_id, main_id = await _ids(s.slug)
    created = await client.post(
        f"/api/v1/projects/{s.slug}/event-types",
        json={
            "name": "ui",
            "display_name": "UI",
            "field_definitions": [
                {"name": "screen", "display_name": "S", "field_type": "string"},
            ],
        },
    )
    assert created.status_code == 201, created.text
    async with TestSessionLocal() as session, session.begin():
        existing = await session.scalar(
            select(ScanConfig).where(ScanConfig.project_id == project_id)
        )
        assert existing is not None
        session.add(
            ScanConfig(
                id=uuid.uuid4(),
                project_id=project_id,
                data_source_id=existing.data_source_id,
                event_type_id=uuid.UUID(created.json()["id"]),
                name="ui scan",
                base_query="SELECT * FROM events",
                event_name_format="ui_{screen}",
            )
        )
        session.add(
            Event(
                id=uuid.uuid4(),
                project_id=project_id,
                branch_id=main_id,
                event_type_id=uuid.UUID(created.json()["id"]),
                name="ui_home",
                source_name="ui_home",
                status="live",
            )
        )
    items: list[dict[str, object]] = [
        {"event_type": "ui", "fields": {"screen": "home"}},
        _se("shop", "open", "tap"),
    ]
    body = await _validate(client, s, items, branch_id)
    assert [item["identity"] for item in body["items"]] == ["ui_home", "shop:open:tap"]
    assert _codes(body) == [[], []]


# --- when there is no merge to read -------------------------------------------


@pytest.mark.asyncio
async def test_without_a_branch_the_answer_says_main(client: AsyncClient) -> None:
    s = await seed_validation_plan(client, "pvm-main")
    body = await _validate(client, s, [_se("shop", "open", "tap")], None)
    assert body["plan"]["merged_with_main"] == {
        "used": False,
        "unavailable": "main",
        "message": "The plan checked is main; there is nothing to merge.",
        "behind_main": None,
        "main_hash": None,
        "conflicts": [],
    }
    _project_id, main_id = await _ids(s.slug)
    on_main = await _validate(client, s, [_se("shop", "open", "tap")], main_id)
    assert on_main["plan"]["merged_with_main"]["unavailable"] == "main"
    plain = await _validate(client, s, [_se("shop", "open", "tap")], None, merged=False)
    assert plain["plan"]["merged_with_main"] is None


@pytest.mark.asyncio
async def test_merge_with_main_and_a_revision_are_refused_together(client: AsyncClient) -> None:
    s = await seed_validation_plan(client, "pvm-revision")
    taken = await client.post(f"/api/v1/projects/{s.slug}/revisions", json={"summary": "r"})
    assert taken.status_code == 201, taken.text
    resp = await client.post(
        s.url,
        params={**MERGED, "revision": taken.json()["id"]},
        json={"items": [_se("shop", "open", "tap")]},
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_an_ended_branch_is_checked_as_it_stands(client: AsyncClient) -> None:
    s = await seed_validation_plan(client, "pvm-ended")
    branch_id = await _branch(client, s.slug)
    async with TestSessionLocal() as session, session.begin():
        branch = await session.get(PlanBranch, branch_id)
        assert branch is not None
        branch.status = "closed"
    body = await _validate(client, s, [_se("shop", "open", "tap")], branch_id)
    report = body["plan"]["merged_with_main"]
    assert (report["used"], report["unavailable"], report["behind_main"]) == (
        False,
        "branch_ended",
        None,
    )


@pytest.mark.asyncio
async def test_an_old_base_falls_back_and_still_says_behind(client: AsyncClient) -> None:
    s = await seed_validation_plan(client, "pvm-old-base")
    branch_id = await _branch(client, s.slug)
    project_id, main_id = await _ids(s.slug)
    await _add_event(project_id, main_id, "shop:cart:open")
    async with TestSessionLocal() as session, session.begin():
        branch = await session.get(PlanBranch, branch_id)
        assert branch is not None
        revision = await session.get(PlanRevision, branch.base_revision_id)
        assert revision is not None
        revision.payload = {**revision.payload, "snapshot_version": 1}

    body = await _validate(client, s, [_se("shop", "cart", "open")], branch_id)
    report = body["plan"]["merged_with_main"]
    assert (report["used"], report["unavailable"], report["behind_main"]) == (
        False,
        "incomplete_base",
        True,
    )
    assert _codes(body) == [["unknown_event"]]

    async with TestSessionLocal() as session, session.begin():
        branch = await session.get(PlanBranch, branch_id)
        assert branch is not None
        branch.base_revision_id = None
    no_base = await _validate(client, s, [_se("shop", "cart", "open")], branch_id)
    assert no_base["plan"]["merged_with_main"]["unavailable"] == "no_base"
    assert no_base["plan"]["merged_with_main"]["behind_main"] is None


@pytest.mark.asyncio
async def test_a_change_main_made_to_an_unplaceable_row_falls_back(client: AsyncClient) -> None:
    """Namesakes on a branch opened before origin ids: main's change has no one home."""
    s = await seed_validation_plan(client, "pvm-blocked")
    branch_id = await _branch(client, s.slug)
    project_id, main_id = await _ids(s.slug)
    async with TestSessionLocal() as session, session.begin():
        branch = await session.get(PlanBranch, branch_id)
        assert branch is not None
        branch.origin_ids_complete = False
        copy = await session.scalar(
            select(Event).where(Event.branch_id == branch_id, Event.name == "shop:open:tap")
        )
        assert copy is not None
        copy.origin_id = None
        session.add(
            Event(
                id=uuid.uuid4(),
                project_id=project_id,
                branch_id=branch_id,
                event_type_id=copy.event_type_id,
                name="shop:open:tap",
                source_name="shop:open:tap2",
                status="live",
            )
        )
    await _edit(Event, main_id, {"source_name": "shop:open:tap"}, description="main edit")

    body = await _validate(client, s, [_se("shop", "open", "tap")], branch_id)
    report = body["plan"]["merged_with_main"]
    assert (report["used"], report["unavailable"], report["behind_main"]) == (
        False,
        "update_blocked",
        True,
    )
    assert "more than once" in report["message"]


@pytest.mark.asyncio
async def test_an_identity_clash_still_merges_and_is_reported(client: AsyncClient) -> None:
    s = await seed_validation_plan(client, "pvm-clash")
    branch_id = await _branch(client, s.slug)
    project_id, main_id = await _ids(s.slug)
    # Main and the branch each add an event with one scan identity.
    await _add_event(project_id, main_id, "shop:cart:open")
    await _add_event(project_id, branch_id, "shop:cart:open")
    async with TestSessionLocal() as session, session.begin():
        await session.execute(
            Event.__table__.update()
            .where(Event.branch_id == branch_id, Event.source_name == "shop:cart:open")
            .values(name="cart opened")
        )
    body = await _validate(client, s, [_se("shop", "cart", "open")], branch_id)
    report = body["plan"]["merged_with_main"]
    assert report["used"] is True
    clashes = [c for c in report["conflicts"] if c["kind"] == "identity_clash"]
    assert clashes == [
        {
            "entity_type": "event",
            "name": "shop:cart:open",
            "label": "shop:cart:open",
            "parent": None,
            "field": "source_name",
            "kind": "identity_clash",
            "taken": "both",
            "stored_choice": False,
            "affects_check": True,
        }
    ]


# --- read-only, keys, extensions ------------------------------------------------


@pytest.mark.asyncio
async def test_the_merged_read_writes_nothing(client: AsyncClient) -> None:
    s = await seed_validation_plan(client, "pvm-readonly")
    branch_id = await _branch(client, s.slug)
    project_id, main_id = await _ids(s.slug)
    await _add_event(project_id, main_id, "shop:cart:open")
    await _edit(Variable, main_id, {"name": "item_kind"}, allowed_values=["hat", "cap"])
    await _edit(Variable, branch_id, {"name": "item_kind"}, allowed_values=["hat", "scarf"])

    async def state() -> tuple[Any, ...]:
        async with TestSessionLocal() as session:
            branch = await session.get(PlanBranch, branch_id)
            assert branch is not None
            return (
                await build_plan_snapshot(session, project_id, branch_id=main_id),
                await build_plan_snapshot(session, project_id, branch_id=branch_id),
                await session.scalar(select(func.count()).select_from(PlanRevision)),
                await session.scalar(select(func.count()).select_from(PlanBranchMergeResolution)),
                branch.updated_at,
                branch.base_revision_id,
            )

    before = await state()
    body = await _validate(client, s, [_se("shop", "cart", "open")], branch_id)
    assert body["plan"]["merged_with_main"]["used"] is True
    assert body["plan"]["merged_with_main"]["conflicts"]
    assert await state() == before


@pytest.mark.asyncio
async def test_check_and_read_keys_may_ask_for_the_merge(
    client: AsyncClient, anon_client: AsyncClient
) -> None:
    from tripl.tests.test_check_runs import _bearer, _issue_key

    s = await seed_validation_plan(client, "pvm-keys")
    branch_id = await _branch(client, s.slug)
    await seed_validation_plan(client, "pvm-keys-other")
    params = {"branch": str(branch_id), **MERGED}
    body = {"items": [_se("shop", "open", "tap")]}
    for scope, project in (("check_upload", s.slug), ("read", s.slug)):
        token = await _issue_key(client, scope, project)
        resp = await anon_client.post(s.url, params=params, json=body, headers=_bearer(token))
        assert resp.status_code == 200, (scope, resp.text)
        assert resp.json()["plan"]["merged_with_main"]["used"] is True
    elsewhere = await _issue_key(client, "check_upload", "pvm-keys-other")
    denied = await anon_client.post(s.url, params=params, json=body, headers=_bearer(elsewhere))
    assert denied.status_code == 404


@pytest.mark.asyncio
async def test_extensions_see_the_merged_plan(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await seed_validation_plan(client, "pvm-policy")
    branch_id = await _branch(client, s.slug)
    project_id, main_id = await _ids(s.slug)
    await _add_event(project_id, main_id, "shop:cart:open")
    seen: list[PlanPolicyContext] = []

    async def violations(_session: Any, context: PlanPolicyContext) -> list[Any]:
        seen.append(context)
        return []

    monkeypatch.setattr(
        plan_validation_service,
        "extensions",
        SimpleNamespace(extensions=lambda: [object()], plan_policy_violations=violations),
    )
    await _validate(client, s, [_se("shop", "cart", "open")], branch_id)
    await _validate(client, s, [_se("shop", "cart", "open")], branch_id, merged=False)
    merged, plain = seen
    assert merged.branch_id == plain.branch_id == branch_id
    assert merged.branch_snapshot is not None
    names = {event["name"] for event in merged.branch_snapshot["events"]}
    assert "shop:cart:open" in names
    assert plain.branch_snapshot is None


@pytest.mark.asyncio
async def test_the_three_sides_are_read_in_a_session_of_their_own(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the database has a consistent-read level, the sides use their own session."""
    from tripl.services import plan_branch_merged_plan_service, plan_branch_service

    s = await seed_validation_plan(client, "pvm-reader")
    branch_id = await _branch(client, s.slug)
    project_id, main_id = await _ids(s.slug)
    await _add_event(project_id, main_id, "shop:cart:open")
    levels = {"sqlite": "SERIALIZABLE"}
    monkeypatch.setattr(plan_branch_service, "_CONSISTENT_READ_ISOLATION", levels)
    monkeypatch.setattr(plan_branch_merged_plan_service, "_CONSISTENT_READ_ISOLATION", levels)
    opened: list[Any] = []
    real = plan_branch_merged_plan_service._begin_consistent_read

    async def spy(session: Any) -> None:
        opened.append(session)
        await real(session)

    monkeypatch.setattr(plan_branch_merged_plan_service, "_begin_consistent_read", spy)
    body = await _validate(client, s, [_se("shop", "cart", "open")], branch_id)
    assert body["plan"]["merged_with_main"]["used"] is True
    assert _codes(body) == [[]]
    assert len(opened) == 1


@pytest.mark.asyncio
async def test_the_reader_does_not_hold_a_second_connection(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request's transaction ends before the reader's begins: one connection at a time.

    A request holding its own connection while it waits for the reader's would,
    with enough checks running at once, leave the pool held by requests that
    all wait.
    """
    from tripl.services import plan_branch_merged_plan_service, plan_branch_service

    s = await seed_validation_plan(client, "pvm-pool")
    branch_id = await _branch(client, s.slug)
    project_id, _main_id = await _ids(s.slug)
    levels = {"sqlite": "SERIALIZABLE"}
    monkeypatch.setattr(plan_branch_service, "_CONSISTENT_READ_ISOLATION", levels)
    monkeypatch.setattr(plan_branch_merged_plan_service, "_CONSISTENT_READ_ISOLATION", levels)
    real = plan_branch_merged_plan_service._begin_consistent_read
    async with TestSessionLocal() as session:
        # What the auth dependency does first: a read that begins the transaction.
        assert await session.get(PlanBranch, branch_id) is not None
        assert session.in_transaction()
        held: list[bool] = []

        async def spy(reader: Any) -> None:
            assert reader is not session
            held.append(session.in_transaction())
            await real(reader)

        monkeypatch.setattr(plan_branch_merged_plan_service, "_begin_consistent_read", spy)
        merged = await plan_branch_merged_plan_service.merged_plan(session, project_id, branch_id)
        assert merged.payload is not None
        assert held == [False]


@pytest.mark.asyncio
async def test_a_branch_closed_before_the_consistent_read_is_checked_as_it_stands(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The branch row is read again inside the consistent read, not trusted from before it.

    A close (or an "Update from main") committed between the request's first
    look at the branch and the reader's snapshot would otherwise pair the old
    row's status, base and origin flags with the newer branch rows.
    """
    from tripl.services import plan_branch_merged_plan_service, plan_branch_service

    s = await seed_validation_plan(client, "pvm-race")
    branch_id = await _branch(client, s.slug)
    levels = {"sqlite": "SERIALIZABLE"}
    monkeypatch.setattr(plan_branch_service, "_CONSISTENT_READ_ISOLATION", levels)
    monkeypatch.setattr(plan_branch_merged_plan_service, "_CONSISTENT_READ_ISOLATION", levels)
    real = plan_branch_merged_plan_service._begin_consistent_read

    async def close_first(reader: Any) -> None:
        async with TestSessionLocal() as other, other.begin():
            branch = await other.get(PlanBranch, branch_id)
            assert branch is not None
            branch.status = "closed"
        await real(reader)

    monkeypatch.setattr(plan_branch_merged_plan_service, "_begin_consistent_read", close_first)
    body = await _validate(client, s, [_se("shop", "open", "tap")], branch_id)
    report = body["plan"]["merged_with_main"]
    assert (report["used"], report["unavailable"]) == (False, "branch_ended")
