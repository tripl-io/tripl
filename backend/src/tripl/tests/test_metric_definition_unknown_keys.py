"""A fact definition refuses a key it does not define, wherever the key sits.

A dropped filter key would save a metric that silently counts every row.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from tripl.schemas.dependency import ImpactRequest
from tripl.schemas.metric_definition import (
    FactOperand,
    MetricDefinitionConfigUpdate,
    MetricDefinitionCreate,
)

_SURFACES: dict[str, tuple[TypeAdapter[Any], dict[str, Any]]] = {
    "create": (TypeAdapter(MetricDefinitionCreate), {"name": "m", "display_name": "M"}),
    "update": (TypeAdapter(MetricDefinitionConfigUpdate), {}),
}


def _operand(**extra: Any) -> dict[str, Any]:
    return {"fact_table_id": str(uuid.uuid4()), "aggregation": "count", **extra}


def _single(extra: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "fact", "interval": "1h", **_operand(**extra)}


def _ratio(role: str, extra: dict[str, Any]) -> dict[str, Any]:
    operands = {"numerator": _operand(), "denominator": _operand()}
    operands[role].update(extra)
    return {"kind": "fact", "composition": "ratio", "interval": "1h", **operands}


_BODIES = {
    "single": _single,
    "numerator": lambda extra: _ratio("numerator", extra),
    "denominator": lambda extra: _ratio("denominator", extra),
}


@pytest.mark.parametrize("surface", _SURFACES)
@pytest.mark.parametrize("position", _BODIES)
@pytest.mark.parametrize("key", ["row_filter", "filters", "where"])
def test_an_unknown_filter_key_is_refused(surface: str, position: str, key: str) -> None:
    adapter, shared = _SURFACES[surface]
    build = _BODIES[position]

    adapter.validate_python({**shared, **build({"row_filters": ["eu"]})})
    with pytest.raises(ValidationError) as refused:
        adapter.validate_python({**shared, **build({key: "eu"})})

    assert [error["type"] for error in refused.value.errors()] == ["extra_forbidden"]


@pytest.mark.parametrize(
    ("sent", "stored"),
    [([], []), (["a", "b"], ["a", "b"]), (["b", "a", "b"], ["b", "a"]), (["a", "a"], ["a"])],
)
def test_repeated_named_filters_are_stored_once_in_order(
    sent: list[str], stored: list[str]
) -> None:
    operand = FactOperand.model_validate(_operand(row_filters=sent))
    single = TypeAdapter(MetricDefinitionConfigUpdate).validate_python(
        _single({"row_filters": sent})
    )

    assert operand.to_config()["row_filters"] == stored
    assert single.to_definition_values()["config"]["row_filters"] == stored


def test_an_impact_request_carries_only_its_changes() -> None:
    assert set(ImpactRequest.model_fields) == {"changes"}
