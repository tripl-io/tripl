"""One widening rule for a property, a key inside an object and a stored schema."""

from itertools import combinations
from typing import Any

import pytest

from tripl.core.property_schema import (
    infer_property_type,
    object_schema_changes,
    type_admits,
    union_object_schemas,
)

SAMPLES: dict[str, object] = {
    "number": 5,
    "boolean": True,
    "date": "2026-01-01",
    "datetime": "2026-01-01T10:00:00Z",
    "string": "free text",
}
NODES: dict[str, dict[str, Any]] = {
    "number": {"type": "number"},
    "boolean": {"type": "boolean"},
    "date": {"type": "string", "format": "date"},
    "datetime": {"type": "string", "format": "date-time"},
    "string": {"type": "string"},
}
# Every set of kinds one type covers; any other mix has no common type.
WIDENED = {
    frozenset({"date", "datetime"}): "datetime",
    frozenset({"date", "string"}): "string",
    frozenset({"datetime", "string"}): "string",
    frozenset({"date", "datetime", "string"}): "string",
} | {frozenset({kind}): kind for kind in SAMPLES}
MIXES = [frozenset(c) for size in range(1, 6) for c in combinations(sorted(SAMPLES), size)]


@pytest.mark.parametrize("kinds", MIXES, ids=lambda kinds: "+".join(sorted(kinds)))
def test_top_level_key_and_item_widen_alike(kinds: frozenset[str]) -> None:
    values = [SAMPLES[kind] for kind in sorted(kinds)]
    expected = WIDENED.get(kinds)

    top = infer_property_type(values)
    nested = infer_property_type([{"key": value} for value in values])
    items = infer_property_type([{"key": values}])

    assert top == (None if expected is None else (expected, None))
    assert nested is not None and items is not None
    assert (nested[1] or {}).get("properties", {}).get("key") == NODES.get(expected or "")
    array = (items[1] or {})["properties"]["key"]
    assert array.get("items") == NODES.get(expected or "")


@pytest.mark.parametrize("stored", SAMPLES)
@pytest.mark.parametrize("observed", SAMPLES)
def test_nested_drift_admits_what_the_property_type_admits(stored: str, observed: str) -> None:
    schema = {"type": "object", "properties": {"key": NODES[stored]}}
    seen = {"type": "object", "properties": {"key": NODES[observed]}}

    changes, _merged = object_schema_changes(schema, [{"key": SAMPLES[observed]}])
    union = union_object_schemas(schema, seen)

    assert (changes == []) is type_admits(stored, observed)
    # No common type: the key keeps the latest scan's node.
    kind = WIDENED.get(frozenset({stored, observed}), observed)
    assert union is not None and union["properties"]["key"] == NODES[kind]
