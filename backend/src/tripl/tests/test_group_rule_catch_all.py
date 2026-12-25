"""A specific group rule followed by a broad one: both groups persist.

The planner names an event after the first rule its raw values match. The pass
that merges stored events must not then hand that group to a later rule whose
pattern also matches what the group event stores: its name and the
``/pattern/`` overrides.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.adapters.base import ColumnInfo
from tripl.core.analyzers.cardinality import BreakdownAnalysis, CardinalityResult
from tripl.core.analyzers.event_generator import (
    GenerationResult,
    generate_events,
    merge_existing_events_for_group_rules,
)
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.project import Project

_Catalog = tuple[Project, EventType, dict[str, FieldDefinition]]

_LONG_NAME = "C" * 600


def _rule(name: str, field: str, pattern: str) -> dict[str, object]:
    return {
        "name": name,
        "condition_logic": "all",
        "conditions": [{"field": field, "pattern": pattern}],
    }


# (specific rule's name, the identity its group gets, the broad rule after it).
_CASES = [
    pytest.param("Clicks", "Clicks", _rule("Everything", "action", ".*"), id="any-value"),
    pytest.param("Clicks", "Clicks", _rule("Everything", "action", "^/"), id="override-literal"),
    pytest.param("Clicks", "Clicks", _rule("Everything", "event_name", ".*"), id="any-name"),
    pytest.param("Clicks", "Clicks", _rule("Everything", "__event_name", "^Cl"), id="group-name"),
    pytest.param("  Clicks ", "Clicks", _rule("Everything", "action", ".*"), id="padded-name"),
    pytest.param(
        _LONG_NAME,
        _LONG_NAME[:497] + "...",
        _rule("Everything", "action", ".*"),
        id="truncated-name",
    ),
]


@pytest.fixture
def catalog(sync_session: Session) -> _Catalog:
    project = Project(id=uuid.uuid4(), name="Groups", slug="groups", description="")
    sync_session.add(project)
    sync_session.flush()
    event_type = EventType(
        id=uuid.uuid4(), project_id=project.id, name="tap", display_name="Tap", description=""
    )
    sync_session.add(event_type)
    sync_session.flush()
    action = FieldDefinition(
        id=uuid.uuid4(),
        event_type_id=event_type.id,
        name="action",
        display_name="Action",
        field_type="string",
        order=0,
    )
    sync_session.add(action)
    sync_session.commit()
    return project, event_type, {"action": action}


def _scan(session: Session, catalog: _Catalog, rules: list[dict[str, object]]) -> GenerationResult:
    project, event_type, fields = catalog
    values = ["click", "view"]
    result = generate_events(
        session,
        project.id,
        event_type.id,
        BreakdownAnalysis(
            results={
                "action": CardinalityResult(
                    column=ColumnInfo("action", "String"),
                    count=len(values),
                    is_low=True,
                    sample_values=values,
                )
            },
            rows=[(value,) for value in values],
            reg_names=["action"],
            json_names=[],
        ),
        fields,
        event_group_rules=rules,
    )
    session.commit()
    return result


def _ids(session: Session, project: Project) -> dict[str | None, uuid.UUID]:
    rows = session.execute(select(Event).where(Event.project_id == project.id)).scalars()
    return {event.source_name: event.id for event in rows}


@pytest.mark.parametrize(("name", "identity", "broad"), _CASES)
def test_every_scan_keeps_the_specific_group(
    sync_session: Session, catalog: _Catalog, name: str, identity: str, broad: dict[str, object]
) -> None:
    rules = [_rule(name, "action", "^click$"), broad]

    first = _scan(sync_session, catalog, rules)
    after_first = _ids(sync_session, catalog[0])
    second = _scan(sync_session, catalog, rules)

    # The collector names raw "click" rows after the specific group, so the map
    # it looks events up in has to hold it.
    assert identity in first.events_by_name
    assert identity in second.events_by_name
    assert len(after_first) == 2
    assert _ids(sync_session, catalog[0]) == after_first, "a rescan re-minted an event"
    assert (first.events_merged, second.events_merged) == (0, 0)
    assert (first.events_created, second.events_created) == (2, 0)


@pytest.mark.parametrize(("name", "identity", "broad"), _CASES)
def test_applying_groups_to_stored_events_keeps_the_specific_group(
    sync_session: Session, catalog: _Catalog, name: str, identity: str, broad: dict[str, object]
) -> None:
    project, event_type, fields = catalog
    # A group an earlier pass made, and one raw event it has yet to absorb.
    for source_name, value in ((identity, "/^click$/"), ("action=click", "click")):
        event = Event(
            id=uuid.uuid4(),
            project_id=project.id,
            event_type_id=event_type.id,
            name=source_name,
            source_name=source_name,
        )
        sync_session.add(event)
        sync_session.flush()
        sync_session.add(
            EventFieldValue(
                id=uuid.uuid4(),
                event_id=event.id,
                field_definition_id=fields["action"].id,
                value=value,
            )
        )
    sync_session.commit()
    group_id = _ids(sync_session, project)[identity]

    merged = merge_existing_events_for_group_rules(
        sync_session,
        project_id=project.id,
        event_type_ids=[event_type.id],
        event_group_rules=[_rule(name, "action", "^click$"), broad],
    )
    sync_session.commit()

    assert merged == 1
    assert _ids(sync_session, project) == {identity: group_id}
