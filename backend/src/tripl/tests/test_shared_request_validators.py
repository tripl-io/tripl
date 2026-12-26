"""A rule on a request field holds on every body that carries the field."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from tripl.json_paths import MAX_PROPERTY_FIELDS
from tripl.schemas.alerting import AlertInboxActionRequest, AlertInboxBulkActionRequest
from tripl.schemas.field_definition import FieldDefinitionCreate, FieldDefinitionUpdate
from tripl.schemas.metric_definition import (
    EventCompositionMetricCreate,
    FactMetricCreate,
    SqlMetricCreate,
)
from tripl.schemas.not_null_update import reject_explicit_nulls
from tripl.schemas.project import ProjectCreate, ProjectUpdate
from tripl.schemas.property_drift import PropertyDriftActionRequest
from tripl.schemas.scan_config import (
    ScanConfigCreate,
    ScanConfigPreviewRequest,
    ScanConfigUpdate,
    ScanDryRunRequest,
)
from tripl.schemas.schema_drift import SchemaDriftActionRequest
from tripl.schemas.variable_value_drift import VariableValueDriftActionRequest

_SOURCE = {"data_source_id": uuid.uuid4(), "base_query": "SELECT 1"}
_SCAN_BODIES: list[tuple[type[BaseModel], dict[str, Any]]] = [
    (ScanConfigCreate, {**_SOURCE, "name": "scan"}),
    (ScanConfigUpdate, {}),
    (ScanConfigPreviewRequest, _SOURCE),
    (ScanDryRunRequest, {**_SOURCE, "event_type_column": "kind"}),
]
_FIELD_BODIES: list[tuple[type[BaseModel], dict[str, Any]]] = [
    (FieldDefinitionCreate, {"name": "f", "display_name": "F", "field_type": "string"}),
    (FieldDefinitionUpdate, {}),
]
_PROJECT_BODIES: list[tuple[type[BaseModel], dict[str, Any]]] = [
    (ProjectCreate, {"name": "P", "slug": "shop"}),
    (ProjectUpdate, {}),
]
_DRIFT_BODIES: list[type[BaseModel]] = [
    PropertyDriftActionRequest,
    SchemaDriftActionRequest,
    VariableValueDriftActionRequest,
]
_INBOX_BODIES: list[tuple[type[BaseModel], dict[str, Any]]] = [
    (AlertInboxActionRequest, {}),
    (AlertInboxBulkActionRequest, {"correlation_group_ids": [uuid.uuid4()]}),
]


def _errors(model: type[BaseModel], body: dict[str, Any]) -> list[tuple[tuple[Any, ...], str]]:
    with pytest.raises(ValidationError) as refused:
        model.model_validate(body)
    return [(error["loc"], error["msg"]) for error in refused.value.errors()]


@pytest.mark.parametrize(("model", "base"), _SCAN_BODIES)
def test_every_scan_body_checks_the_query_and_its_column_lists(
    model: type[BaseModel], base: dict[str, Any]
) -> None:
    for query in ("", "DROP TABLE t", "SELECT 1; SELECT 2"):
        assert [loc for loc, _ in _errors(model, {**base, "base_query": query})] == [
            ("base_query",)
        ]
    assert _errors(model, {**base, "json_value_paths": ["no_path"]}) == [
        (
            ("json_value_paths",),
            "Value error, json_value_paths must use <json_column>.<nested.path> format",
        )
    ]
    accepted = model.model_validate(
        {**base, "json_value_paths": ["p.a", "p.a"], "json_string_columns": [" raw ", "raw"]}
    )
    assert (accepted.json_value_paths, accepted.json_string_columns) == (["p.a"], ["raw"])  # type: ignore[attr-defined]


@pytest.mark.parametrize("field", ["metric_breakdown_columns", "distribution_drift_fields"])
@pytest.mark.parametrize(("model", "base"), _SCAN_BODIES[:2])
def test_a_scalar_column_list_names_itself_when_it_is_refused(
    model: type[BaseModel], base: dict[str, Any], field: str
) -> None:
    accepted = model.model_validate({**base, field: [" country ", "country", "", "props.plan"]})
    assert getattr(accepted, field) == ["country", "props.plan"]

    [(loc, message)] = _errors(model, {**base, field: ["props.bad-key"]})
    assert loc == (field,) and message.startswith(f"Value error, {field}: ")
    too_many = [f"props.p{index}" for index in range(MAX_PROPERTY_FIELDS + 1)]
    assert _errors(model, {**base, field: too_many}) == [
        ((field,), f"Value error, {field} can list at most {MAX_PROPERTY_FIELDS} properties")
    ]


@pytest.mark.parametrize(("model", "base"), _FIELD_BODIES)
def test_a_field_contract_is_checked_on_create_and_patch(
    model: type[BaseModel], base: dict[str, Any]
) -> None:
    [(loc, message)] = _errors(model, {**base, "contract_regex": "["})
    assert loc == ("contract_regex",) and message.startswith("Value error, Invalid regex: ")
    assert _errors(model, {**base, "contract_min_value": 2, "contract_max_value": 1}) == [
        ((), "Value error, contract_min_value must be <= contract_max_value")
    ]
    for value in (float("inf"), float("nan")):
        assert [loc for loc, _ in _errors(model, {**base, "contract_max_value": value})] == [
            ("contract_max_value",)
        ]
    model.model_validate({**base, "contract_regex": None, "contract_min_value": 1})


@pytest.mark.parametrize(("model", "base"), _PROJECT_BODIES)
def test_a_project_timezone_is_trimmed_and_known(
    model: type[BaseModel], base: dict[str, Any]
) -> None:
    accepted = model.model_validate({**base, "timezone": " Europe/Moscow "})
    assert accepted.timezone == "Europe/Moscow"  # type: ignore[attr-defined]
    for value in ("Mars/Olympus", "", "x" * 65, None):
        assert [loc for loc, _ in _errors(model, {**base, "timezone": value})] == [("timezone",)]
    assert "timezone" not in model.model_validate(base).model_fields_set


@pytest.mark.parametrize("model", _DRIFT_BODIES)
def test_every_drift_snooze_needs_a_future_end_and_only_a_snooze_has_one(
    model: type[BaseModel],
) -> None:
    now = datetime.now(UTC)
    later = now + timedelta(days=1)
    assert _errors(model, {"action": "snooze"}) == [
        ((), "Value error, snoozed_until is required when action is snooze")
    ]
    assert _errors(model, {"action": "snooze", "snoozed_until": now - timedelta(days=1)}) == [
        ((), "Value error, snoozed_until must be in the future")
    ]
    for action in ("accept", "false_positive", "reopen"):
        assert _errors(model, {"action": action, "snoozed_until": later}) == [
            ((), "Value error, snoozed_until is only meaningful when action is snooze")
        ]
        model.model_validate({"action": action})
    snoozed = model.model_validate(
        {"action": "snooze", "snoozed_until": later.replace(tzinfo=None)}
    )
    assert snoozed.snoozed_until == later  # type: ignore[attr-defined]


@pytest.mark.parametrize(("model", "base"), _INBOX_BODIES)
def test_one_and_many_incidents_share_the_mute_and_note_rules(
    model: type[BaseModel], base: dict[str, Any]
) -> None:
    later = datetime.now(UTC) + timedelta(days=1)
    assert _errors(model, {**base, "action": "note"}) == [
        ((), "Value error, note is required when action is note")
    ]
    for action in ("acknowledge", "resolve", "reopen"):
        assert _errors(model, {**base, "action": action, "muted_until": later}) == [
            ((), "Value error, muted_until is only meaningful when action is mute")
        ]
    # No end is the indefinite mute, unlike a drift snooze.
    model.model_validate({**base, "action": "mute"})
    model.model_validate({**base, "action": "note", "note": ""})


def test_only_the_bulk_body_refuses_a_false_positive() -> None:
    (one, one_base), (many, many_base) = _INBOX_BODIES
    one.model_validate({**one_base, "action": "false_positive"})
    [(_, message)] = _errors(many, {**many_base, "action": "false_positive"})
    assert message.startswith("Value error, false_positive cannot be applied in bulk.")


def test_a_refused_null_names_every_field_and_the_way_out() -> None:
    with pytest.raises(ValueError) as refused:
        reject_explicit_nulls({"b": None, "a": None, "c": None, "d": 1}, {"a", "b", "d"})
    assert str(refused.value) == (
        "Field(s) cannot be null: a, b. Omit a field to leave it unchanged."
    )


def test_every_metric_kind_stores_both_halves_of_its_create_body() -> None:
    presentation = {"name": "m", "display_name": "M", "unit": "USD"}
    event_id = uuid.uuid4()
    creates = (
        FactMetricCreate(
            **presentation, interval="1h", fact_table_id=uuid.uuid4(), aggregation="count"
        ),
        SqlMetricCreate(
            **presentation,
            interval="1h",
            data_source_id=uuid.uuid4(),
            config={"metric_sql": "SELECT ts, value FROM t", "time_column": "ts"},
        ),
        EventCompositionMetricCreate(
            **presentation, composition="single", numerator_event_id=event_id
        ),
    )
    for create in creates:
        values = create.to_create_values()
        assert (values["name"], values["unit"]) == ("m", "USD")
        definition = create.to_definition_values()
        assert {key: values[key] for key in definition} == definition
        assert set(definition) < set(values)
