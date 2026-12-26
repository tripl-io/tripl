"""Built-in project templates are valid, deterministic data (F21, GH #274).

Pure: no database. Every template is checked for internal consistency and
against the real Pydantic create schemas, so a template can never seed a row the
editor itself would refuse.
"""

import importlib
import re
import uuid
from collections.abc import Sequence

import pytest

from tripl.models.domain_enums import FieldDefinitionType
from tripl.schemas.event import EventCreate, EventFieldValueIn
from tripl.schemas.event_type import EventTypeCreate
from tripl.schemas.field_definition import FieldDefinitionCreate
from tripl.schemas.plan_branch import PlanBranchCreate
from tripl.schemas.project import ProjectCreate
from tripl.schemas.variable import VariableCreate
from tripl.services.project_templates import TEMPLATES, get_template, list_templates
from tripl.services.project_templates.model import ProjectTemplate
from tripl.services.projects import project_template_service

_IDS = [t.id for t in TEMPLATES]
_SNAKE_CASE = re.compile(r"[a-z][a-z0-9_]*")
_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
_VARIABLE_REF = re.compile(r"\$\{([^{}]*)\}")
# Templates are generic industry content: no hosts, URLs, e-mail addresses or
# internal ticket keys that would tie them to a real organisation.
_FORBIDDEN = ("http://", "https://", "@", ".com", "jira", "tripl-")


def _all_text(template: ProjectTemplate) -> str:
    return repr(template).lower()


def test_display_order_and_ids() -> None:
    assert _IDS == ["ecommerce", "subscriptions", "mobile_games", "b2b_saas"]
    assert list(list_templates()) == list(TEMPLATES)
    assert get_template("ecommerce") is TEMPLATES[0]
    assert get_template("nope") is None


def test_ids_and_branch_names_are_unique() -> None:
    assert len(set(_IDS)) == len(_IDS)
    branch_names = [t.branch_name for t in TEMPLATES]
    assert len(set(branch_names)) == len(branch_names)


def _assert_unique_snake_case(names: Sequence[str]) -> None:
    assert len(set(names)) == len(names), names
    for name in names:
        assert _SNAKE_CASE.fullmatch(name), name


@pytest.mark.parametrize("template", TEMPLATES, ids=_IDS)
def test_template_plan_is_consistent(template: ProjectTemplate) -> None:
    assert template.version >= 1
    assert template.name.strip()
    assert template.branch_name.lower() != "main"
    _assert_unique_snake_case([template.id])
    _assert_unique_snake_case([et.name for et in template.event_types])
    _assert_unique_snake_case([var.name for var in template.variables])
    for et in template.event_types:
        assert _COLOR.fullmatch(et.color), et.name
        _assert_unique_snake_case([fd.name for fd in et.fields])
        _assert_unique_snake_case([ev.name for ev in template.events if ev.event_type == et.name])
        for fd in et.fields:
            is_enum = fd.field_type == FieldDefinitionType.enum
            assert bool(fd.enum_options) == is_enum, f"{et.name}.{fd.name}"


@pytest.mark.parametrize("template", TEMPLATES, ids=_IDS)
def test_template_events_fit_their_type(template: ProjectTemplate) -> None:
    fields_of = {et.name: {fd.name: fd for fd in et.fields} for et in template.event_types}
    variable_names = {var.name for var in template.variables}
    for ev in template.events:
        fields = fields_of[ev.event_type]
        given = [name for name, _value in ev.field_values]
        assert len(set(given)) == len(given), ev.name
        assert len(set(ev.tags)) == len(ev.tags), ev.name
        assert all(tag and tag == tag.strip().lower() for tag in ev.tags), ev.name
        assert {fd.name for fd in fields.values() if fd.is_required} <= set(given), ev.name
        for field_name, value in ev.field_values:
            fd = fields[field_name]
            where = f"{ev.name}.{field_name}={value}"
            refs = _VARIABLE_REF.findall(value)
            assert set(refs) <= variable_names, where
            if refs:
                continue
            if fd.field_type == FieldDefinitionType.enum:
                assert value in (fd.enum_options or ()), where
            elif fd.field_type == FieldDefinitionType.number:
                float(value)
            elif fd.field_type == FieldDefinitionType.boolean:
                assert value in ("true", "false"), where


@pytest.mark.parametrize("template", TEMPLATES, ids=_IDS)
def test_template_suggestions_reference_the_plan(template: ProjectTemplate) -> None:
    event_names = {ev.name for ev in template.events}
    _assert_unique_snake_case([metric.name for metric in template.metric_suggestions])
    _assert_unique_snake_case([alert.name for alert in template.alert_suggestions])
    for metric in template.metric_suggestions:
        referenced = {metric.numerator_event, metric.denominator_event} - {None}
        assert referenced <= event_names, metric.name
        if metric.kind == "event_composition":
            assert (metric.denominator_event is not None) == (metric.composition == "ratio")
        else:
            assert not referenced, metric.name


@pytest.mark.parametrize("template", TEMPLATES, ids=_IDS)
def test_template_has_realistic_size(template: ProjectTemplate) -> None:
    counts = template.counts()
    assert counts.event_types >= 3
    assert counts.events >= 7
    assert counts.variables >= 3
    assert 3 <= counts.metric_suggestions <= 5
    assert 2 <= counts.alert_suggestions <= 3


@pytest.mark.parametrize("template", TEMPLATES, ids=_IDS)
def test_every_event_type_is_used(template: ProjectTemplate) -> None:
    used = {ev.event_type for ev in template.events}
    assert {et.name for et in template.event_types} <= used


@pytest.mark.parametrize("template_id", _IDS)
def test_templates_are_deterministic(template_id: str) -> None:
    # Each template module is named after its id.
    module = importlib.import_module(f"tripl.services.project_templates.{template_id}")
    reloaded = importlib.reload(module).TEMPLATE
    assert reloaded == get_template(template_id)
    assert project_template_service.render_branch_description(
        reloaded
    ) == project_template_service.render_branch_description(reloaded)
    first = project_template_service.list_template_summaries()
    second = project_template_service.list_template_summaries()
    assert first == second


@pytest.mark.parametrize("template", TEMPLATES, ids=_IDS)
def test_template_rows_pass_the_real_create_schemas(template: ProjectTemplate) -> None:
    PlanBranchCreate(name=template.branch_name)
    ProjectCreate(name="x", slug="x", template_id=template.id)
    fake_type_id = uuid.uuid4()
    for et in template.event_types:
        EventTypeCreate(
            name=et.name,
            display_name=et.display_name,
            description=et.description,
            color=et.color,
            field_definitions=[
                FieldDefinitionCreate(
                    name=fd.name,
                    display_name=fd.display_name,
                    field_type=fd.field_type,
                    is_required=fd.is_required,
                    enum_options=list(fd.enum_options) if fd.enum_options is not None else None,
                    description=fd.description,
                )
                for fd in et.fields
            ],
        )
    for var in template.variables:
        VariableCreate(
            name=var.name,
            variable_type=var.variable_type.value,
            description=var.description,
            allowed_values=list(var.allowed_values),
        )
    for ev in template.events:
        created = EventCreate(
            event_type_id=fake_type_id,
            name=ev.name,
            title=ev.title,
            description=ev.description,
            tags=list(ev.tags),
            field_values=[
                EventFieldValueIn(field_definition_id=uuid.uuid4(), value=value)
                for _name, value in ev.field_values
            ],
        )
        # Tags are stored exactly as the template spells them.
        assert created.tags == list(ev.tags)


@pytest.mark.parametrize("template", TEMPLATES, ids=_IDS)
def test_template_content_is_generic(template: ProjectTemplate) -> None:
    text = _all_text(template)
    assert text.isascii()
    for needle in _FORBIDDEN:
        assert needle not in text


@pytest.mark.parametrize("template", TEMPLATES, ids=_IDS)
def test_branch_description_lists_every_suggestion(template: ProjectTemplate) -> None:
    description = project_template_service.render_branch_description(template)
    assert template.name in description
    assert f"version {template.version}" in description
    assert "not created: need a data source or scan" in description
    assert "not created: need an alert destination" in description
    for metric in template.metric_suggestions:
        assert metric.name in description
        assert metric.display_name in description
    for alert in template.alert_suggestions:
        assert alert.name in description


def test_summaries_match_templates() -> None:
    summaries = project_template_service.list_template_summaries()
    assert [s.id for s in summaries] == _IDS
    for summary, template in zip(summaries, TEMPLATES, strict=True):
        counts = template.counts()
        assert summary.counts.event_types == counts.event_types
        assert summary.counts.fields == counts.fields
        assert summary.counts.events == counts.events
        assert summary.counts.variables == counts.variables
        assert summary.counts.metric_suggestions == len(summary.metric_suggestions)
        assert summary.counts.alert_suggestions == len(summary.alert_suggestions)
        assert summary.event_type_names == [et.name for et in template.event_types]
        assert all(a.needs == "alert_destination" for a in summary.alert_suggestions)


def test_resolve_unknown_template_is_422() -> None:
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as caught:
        project_template_service.resolve_template("does-not-exist")
    assert caught.value.status_code == 422
    assert caught.value.detail == "Unknown project template"


def test_summary_metric_kinds_match_the_metric_model() -> None:
    from tripl.models.domain_enums import MetricKind

    for summary in project_template_service.list_template_summaries():
        for metric in summary.metric_suggestions:
            assert metric.kind in {k.value for k in MetricKind}
            if metric.kind == MetricKind.event_composition.value:
                assert metric.composition in {"single", "ratio"}
                assert metric.numerator_event is not None
            else:
                assert metric.composition is None
                assert metric.numerator_event is None
                assert metric.needs == "data_source"
