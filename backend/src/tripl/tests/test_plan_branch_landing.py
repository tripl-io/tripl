"""What a merge writes onto main, read off three snapshots."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from tripl.services.plan.plan_branch_landing import (
    merged_status,
    plan_merge,
    takes_deleted_identity,
)
from tripl.services.plan.plan_branch_three_way_model import Op
from tripl.tests._branch_conflicts import _event, _sides


def _ops(
    base: dict[str, Any], main: dict[str, Any], branch: dict[str, Any], *, complete: bool = True
) -> list[tuple[str, str, tuple[str, ...]]]:
    ops = plan_merge(base, main, branch, origins_complete=complete).ops
    return [(op.kind, op.entity_type, op.fields) for op in ops]


def test_only_what_the_branch_changed_lands() -> None:
    base, main, branch = _sides()
    assert _ops(base, main, branch) == []
    main["events"][0]["title"] = "main"
    branch["events"][0]["description"] = "branch"
    branch["meta_fields"][0]["order"] = 3
    assert _ops(base, main, branch) == [
        ("write", "meta_field", ("order",)),
        ("write", "event", ("description",)),
    ]
    main["meta_fields"][0]["order"] = 5
    assert _ops(base, main, branch) == [("write", "event", ("description",))]


def test_a_write_goes_from_the_branch_item_to_mains_row() -> None:
    base, main, branch = _sides()
    branch["events"][0]["description"] = "branch"
    [op] = plan_merge(base, main, branch, origins_complete=True).ops
    assert op.branch is main["events"][0]
    assert op.main is branch["events"][0]


def test_mains_deletion_stands_and_the_branchs_lands() -> None:
    base, main, branch = _sides()
    main["variables"] = []
    branch["relations"] = []
    assert _ops(base, main, branch) == [("delete", "relation", ())]


def test_a_photo_comment_lands_though_it_is_not_plan_content() -> None:
    base, main, branch = _sides()
    for side in (base, main, branch):
        side["events"][0]["photos"] = [{"kind": "photo", "sort_order": 0, "comments": []}]
    branch["events"][0]["photos"] = [
        {"kind": "photo", "sort_order": 0, "comments": [{"body_fingerprint": "x", "replies": []}]}
    ]
    assert _ops(base, main, branch) == [("write", "event", ("photos",))]


@pytest.mark.parametrize(
    ("base", "main", "branch", "expected"),
    [
        ("draft", "draft", "live", ("live", False)),
        ("draft", "live", "in_review", ("live", True)),
        ("draft", "live", "draft", ("live", False)),
        ("live", "live", "archived", ("live", True)),
        ("draft", "archived", "archived", ("archived", False)),
        (None, "draft", "live", ("live", False)),
        (None, "live", "draft", ("live", True)),
    ],
)
def test_a_status_only_moves_forward_and_never_to_archived(
    base: str | None, main: str, branch: str, expected: tuple[str, bool]
) -> None:
    before = {"status": base} if base is not None else None
    assert merged_status(before, {"status": main}, {"status": branch}) == expected


def test_a_rename_without_origin_ids_stays_one_row() -> None:
    base, main, branch = _sides()
    for side in (base, main, branch):
        side["events"][0]["source_name"] = "S"
    branch["events"][0].pop("origin_id", None)
    branch["events"][0]["name"] = "bought"
    assert _ops(base, main, branch, complete=False) == [("write", "event", ("name",))]


def test_of_namesakes_without_origin_ids_the_last_one_lands() -> None:
    base, main, branch = _sides()
    for side, prefix in ((base, "ev"), (main, "ev"), (branch, "copy")):
        side["events"] = [_event(f"{prefix}-{index}", "purchase") for index in (1, 2)]
    branch["events"][0]["description"] = "first"
    branch["events"][1]["description"] = "last"
    [op] = plan_merge(base, main, branch, origins_complete=False).ops
    assert op.kind == "write"
    assert op.branch is main["events"][1]
    assert op.main is branch["events"][1]


def test_a_row_may_not_take_the_identity_of_one_the_merge_deletes() -> None:
    gone = _event("ev-1", "a", source_name="S")
    taker = _event("ev-2", "b", source_name="S")
    other_type = _event("ev-3", "b", et="screen", source_name="S")
    delete = Op("delete", "event", branch=gone)
    held = copy.deepcopy(taker) | {"source_name": "T"}
    assert takes_deleted_identity([delete, Op("create", "event", main=taker)])
    assert takes_deleted_identity(
        [delete, Op("write", "event", branch=held, main=taker, fields=("source_name",))]
    )
    assert not takes_deleted_identity([delete, Op("create", "event", main=other_type)])
    assert not takes_deleted_identity([Op("create", "event", main=taker)])


def test_values_land_naming_variables_as_main_holds_them() -> None:
    """Two names main swapped, in an event the branch added and in one it edited."""
    base, main, branch = _sides()
    for side in (base, main, branch):
        side["variables"].append(
            {**side["variables"][0], "id": "var-2", "name": "amount", "source_name": "S2"}
        )
    main["variables"][0]["name"], main["variables"][1]["name"] = "amount", "currency"
    branch["variables"][0]["description"] = "edited"
    value = [{"field_name": "name", "value": "${currency}-${amount}-${other}"}]
    branch["events"][0]["field_values"] = value
    branch["events"].append(_event("b-new", "refund", meta_values=copy.deepcopy(value)))

    ops = plan_merge(base, main, branch, origins_complete=True).ops

    landed = [(op.kind, op.main) for op in ops if op.entity_type == "event"]
    expected = [{"field_name": "name", "value": "${amount}-${currency}-${other}"}]
    assert [kind for kind, _ in landed] == ["write", "create"]
    assert landed[0][1] is not None and landed[0][1]["field_values"] == expected
    assert landed[1][1] is not None and landed[1][1]["meta_values"] == expected
    assert value[0]["value"] == "${currency}-${amount}-${other}"


@pytest.mark.parametrize(("source", "refused"), [(None, True), ("S", False)])
def test_a_rename_onto_a_deleted_variables_name_needs_its_identity(
    source: str | None, refused: bool
) -> None:
    ops = [
        Op("delete", "variable", branch={"name": "b", "source_name": source}),
        Op(
            "write",
            "variable",
            branch={"name": "a", "source_name": "T"},
            main={"name": "b", "source_name": "T"},
            fields=("name",),
        ),
    ]
    assert takes_deleted_identity(ops) is refused
