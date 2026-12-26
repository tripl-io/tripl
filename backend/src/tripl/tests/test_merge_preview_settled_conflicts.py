"""The merge preview of an event whose conflicts are all settled by stored choices.

The snapshots and choices are given directly; everything after reading them is
the service's own code.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from tripl.schemas.plan_branch import MergedEventPreview
from tripl.services.plan import plan_branch_merge_preview_service as service
from tripl.services.plan.plan_branch_sides import Sides
from tripl.services.plan.plan_branch_three_way import plan_three_way
from tripl.tests._branch_conflicts import _sides

Snapshot = dict[str, Any]
MAIN_ID, BRANCH_ID = str(uuid.UUID(int=1)), str(uuid.UUID(int=2))
UNSET = {
    "title": "",
    "sunset_at": None,
    "superseded_by": None,
    "required_presence_threshold": None,
}


def _event_sides(**base_fields: Any) -> tuple[Snapshot, Snapshot, Snapshot]:
    base, main, branch = _sides()
    for side, id_ in ((base, MAIN_ID), (main, MAIN_ID), (branch, BRANCH_ID)):
        side["events"][0].update({**UNSET, **base_fields, "id": id_})
    branch["events"][0]["origin_id"] = MAIN_ID
    return base, main, branch


async def _settled_preview(
    monkeypatch: pytest.MonkeyPatch,
    sides: tuple[Snapshot, Snapshot, Snapshot],
    choice: str,
    **target: Any,
) -> MergedEventPreview:
    """The preview with every conflict of ``sides`` settled as ``choice``."""
    base, main, branch = sides
    rows = plan_three_way(base, main, branch, origins_complete=True).rows
    choices = {(row["entity_type"], row["name"], row["field"]): choice for row in rows}
    assert choices
    plan = plan_three_way(base, main, branch, origins_complete=True, resolutions=choices)
    row = SimpleNamespace(status="draft", kind="working", origin_ids_complete=True)
    for name, answer in {
        "_resolve_project": SimpleNamespace(id=uuid.uuid4()),
        "_get_branch": row,
        "ensure_main_branch_id": uuid.uuid4(),
        "read_sides": Sides(base, main, branch),
        "plan_with_choices": (plan, choices),
    }.items():
        monkeypatch.setattr(service, name, AsyncMock(return_value=answer))
    monkeypatch.setattr(service, "require_complete_base", lambda _base: None)
    return await service.merge_preview_event(AsyncMock(), "demo", uuid.uuid4(), **target)


def _override(values: list[str]) -> list[Snapshot]:
    return [
        {
            "event_type_name": "track",
            "event_name": "purchase",
            "values": values,
            "required": False,
        }
    ]


def _marked(preview: MergedEventPreview) -> set[tuple[str, str]]:
    marked = {
        (group, row.key)
        for group in ("attributes", "field_values", "meta_values", "tags")
        for row in getattr(preview, group)
        if row.main_moved
    }
    return marked | {("properties", row.name) for row in preview.properties if row.main_moved}


MAIN_ONLY_EDITS: dict[str, tuple[str, Any, Any, tuple[str, str]]] = {
    "attribute": ("title", "t0", "tm", ("attributes", "title")),
    "field value": (
        "field_values",
        [{"field_name": "name", "value": "a"}],
        [{"field_name": "name", "value": "b"}],
        ("field_values", "name"),
    ),
    "meta value": (
        "meta_values",
        [{"meta_field_name": "team", "value": "a"}],
        [{"meta_field_name": "team", "value": "b"}],
        ("meta_values", "team"),
    ),
    "tag": ("tags", ["x"], ["x", "y"], ("tags", "y")),
}


@pytest.mark.parametrize("choice", ["ours", "theirs"])
@pytest.mark.parametrize("edit", [*MAIN_ONLY_EDITS, "property"])
async def test_a_settled_conflict_keeps_the_marks_of_mains_other_edits(
    monkeypatch: pytest.MonkeyPatch, edit: str, choice: str
) -> None:
    if edit == "property":
        sides = _event_sides()
        for side in sides:
            side["variables"][0]["event_value_overrides"] = _override(["free"])
        sides[1]["variables"][0]["event_value_overrides"] = _override(["free", "pro"])
        mark = ("properties", "currency")
    else:
        key, before, after, mark = MAIN_ONLY_EDITS[edit]
        sides = _event_sides(**{key: before})
        sides[1]["events"][0][key] = after
    sides[1]["events"][0]["description"] = "main"
    sides[2]["events"][0]["description"] = "branch"

    preview = await _settled_preview(monkeypatch, sides, choice, event_id=uuid.UUID(BRANCH_ID))

    assert _marked(preview) == {mark}
    [description] = [row for row in preview.attributes if row.key == "description"]
    assert description.value == ("main" if choice == "ours" else "branch")


@pytest.mark.parametrize("choice", ["ours", "theirs"])
@pytest.mark.parametrize(
    "target",
    [
        {"event_id": uuid.UUID(BRANCH_ID)},
        {"event_id": uuid.UUID(MAIN_ID)},
        {"event_type": "track", "event_name": "purchase"},
        {"event_type": "track", "event_name": "main_name"},
        {"event_type": "track", "event_name": "branch_name"},
    ],
    ids=["branch id", "main id", "base name", "main name", "branch name"],
)
async def test_a_settled_rename_is_shown_the_same_for_every_target(
    monkeypatch: pytest.MonkeyPatch, target: dict[str, Any], choice: str
) -> None:
    sides = _event_sides()
    sides[1]["events"][0].update(name="main_name", description="main")
    sides[2]["events"][0].update(name="branch_name", description="branch")

    preview = await _settled_preview(monkeypatch, sides, choice, **target)

    [description] = [row for row in preview.attributes if row.key == "description"]
    assert (preview.name, description.value) == (
        ("main_name", "main") if choice == "ours" else ("branch_name", "branch")
    )
