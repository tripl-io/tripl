"""Dotted name-format keys read from a payload's literal objects."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from tripl.core.name_template import resolve_dotted_keys
from tripl.core.plan_validation import (
    Finding,
    PlanEvent,
    PlanEventType,
    PlanField,
    PlanSnapshot,
    ValidationItem,
    check_item,
    resolve_item,
)

TYPE_ID = uuid.uuid4()


def _run(
    properties: dict[str, Any],
    *,
    identity: str = "a:home",
    complete: bool = True,
    name_format: str = "{page}:{p.screen}",
    name: str | None = None,
) -> tuple[list[Finding], str | None]:
    event = PlanEvent(
        id=uuid.uuid4(), event_type_id=TYPE_ID, name=identity, identity=identity, status="live"
    )
    plan = PlanSnapshot(
        types_by_name={
            "t": PlanEventType(
                id=TYPE_ID,
                name="t",
                name_format=name_format,
                fields={"page": PlanField("page", "string"), "p": PlanField("p", "json")},
            )
        },
        events=[event],
    )
    item = ValidationItem(
        ref="a",
        event_type="t",
        name=name,
        fields={},
        properties=properties,
        complete=complete,
    )
    res = resolve_item(item, plan)
    return check_item(res, plan, None, strict=True), res.identity


@pytest.mark.parametrize(
    ("properties", "identity"),
    [
        ({"p": {"screen": "home"}}, "a:home"),
        ({"screen": "home"}, "a:home"),
        ({"p": '{"screen": "home"}'}, "a:home"),
        ({"p": {"screen": "1.10"}}, "a:1.10"),
        ({"screen": "2.0"}, "a:2.0"),
        ({"p": {"screen": True}}, "a:true"),
        ({"p": {"screen": 3.0}}, "a:3"),
    ],
)
def test_literal_values_fill_the_dotted_key(properties: dict[str, Any], identity: str) -> None:
    findings, built = _run({"page": "a", **properties}, identity=identity)
    assert built == identity
    # No event context here, so a top-level key is only an unknown field.
    assert [f.code for f in findings if f.code != "unknown_field"] == []


@pytest.mark.parametrize("complete", [True, False])
@pytest.mark.parametrize(
    "properties",
    [{"p": {"screen": "home"}}, {"p": '{"screen": "home"}'}, {"screen": "home"}],
)
def test_the_rule_wins_over_the_item_name_in_every_shape(
    properties: dict[str, Any], complete: bool
) -> None:
    findings, built = _run(
        properties, identity="home", complete=complete, name_format="{p.screen}", name="Screen view"
    )
    assert built == "home"
    assert "unknown_event" not in [f.code for f in findings]


@pytest.mark.parametrize("properties", [{}, {"other": "x"}, {"screen": None}])
def test_the_item_name_is_used_when_no_rule_key_is_readable(properties: dict[str, Any]) -> None:
    built = _run(properties, identity="home", name_format="{p.screen}", name="Screen view")[1]
    assert built == "Screen view"


@pytest.mark.parametrize("properties", [{"p": {"other": "x"}}, {"other": "x"}, {"p": {}}])
def test_an_absent_path_renders_empty_in_a_complete_payload(properties: dict[str, Any]) -> None:
    assert _run({"page": "a", **properties})[1] == "a:"


@pytest.mark.parametrize(
    "properties",
    [{"p": None}, {"p": {"screen": None}}, {"screen": None}, {"p": {"screen": "${s}"}}],
)
def test_an_unreadable_value_stays_a_hole(properties: dict[str, Any]) -> None:
    built = _run({"page": "a", **properties}, complete=False)[1]
    assert built is not None and "${" in built


@pytest.mark.parametrize("leaf", ["1.10", "2.0", "1e3", "007", '{"b":1,"a":2}', " true "])
def test_string_leaves_are_not_decoded_twice(leaf: str) -> None:
    import json

    resolved = resolve_dotted_keys("{col.v}", {"col": json.dumps({"v": leaf})})
    assert resolved["col.v"] == leaf
