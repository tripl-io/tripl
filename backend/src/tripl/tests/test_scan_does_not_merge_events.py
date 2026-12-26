"""A scan names incoming rows by the group rules and leaves stored events alone.

Folding the events the catalog already holds is the Apply groups action.
"""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.adapters.base import ColumnInfo
from tripl.core.analyzers._event_generator_merge import merge_existing_events_for_group_rules
from tripl.core.analyzers.cardinality import BreakdownAnalysis, CardinalityResult
from tripl.core.analyzers.event_generator import generate_events
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.project import Project
from tripl.models.variable_value import VariableValue

_CLICKS = [
    {
        "name": "Clicks",
        "condition_logic": "all",
        "conditions": [{"field": "action", "pattern": "^click"}],
    }
]
# Matches the template a high-cardinality column stores and no warehouse value.
_TEMPLATES = [
    {
        "name": "Templates",
        "condition_logic": "all",
        "conditions": [{"field": "action", "pattern": r"\$\{"}],
    }
]


@pytest.fixture
def catalog(sync_session: Session) -> tuple[Project, EventType, dict[str, FieldDefinition]]:
    project = Project(id=uuid.uuid4(), name="Scan", slug="scan", description="")
    sync_session.add(project)
    sync_session.flush()
    event_type = EventType(id=uuid.uuid4(), project_id=project.id, name="tap", display_name="Tap")
    sync_session.add(event_type)
    sync_session.flush()
    action = FieldDefinition(
        id=uuid.uuid4(),
        event_type_id=event_type.id,
        name="action",
        display_name="Action",
        field_type="string",
    )
    sync_session.add(action)
    sync_session.commit()
    return project, event_type, {"action": action}


def _analysis(values: list[str], *, is_low: bool) -> BreakdownAnalysis:
    return BreakdownAnalysis(
        results={
            "action": CardinalityResult(
                column=ColumnInfo("action", "String"),
                count=len(values),
                is_low=is_low,
                sample_values=values,
            )
        },
        rows=[(value,) for value in values[:5]],
        reg_names=["action"],
        json_names=[],
    )


@pytest.mark.parametrize("create_events", [True, False])
@pytest.mark.parametrize("status", ["draft", "live", "archived"])
def test_a_stored_event_a_rule_claims_survives_the_scan(
    sync_session: Session,
    catalog: tuple[Project, EventType, dict[str, FieldDefinition]],
    status: str,
    create_events: bool,
) -> None:
    project, event_type, fields = catalog
    old = Event(
        id=uuid.uuid4(),
        project_id=project.id,
        event_type_id=event_type.id,
        name="click-old",
        source_name="click-old",
        status=status,
    )
    sync_session.add(old)
    sync_session.flush()
    sync_session.add(
        EventFieldValue(
            id=uuid.uuid4(),
            event_id=old.id,
            field_definition_id=fields["action"].id,
            value="click-old",
        )
    )
    sync_session.commit()

    result = generate_events(
        sync_session,
        project.id,
        event_type.id,
        _analysis(["click-a", "click-b"], is_low=True),
        fields,
        event_group_rules=_CLICKS,
        create_events=create_events,
    )
    sync_session.commit()

    assert result.events_grouped == 2
    identities = set(sync_session.execute(select(Event.source_name)).scalars())
    assert identities == ({"click-old", "Clicks"} if create_events else {"click-old"})


def test_a_rule_that_only_matches_the_stored_template_waits_for_apply_groups(
    sync_session: Session, catalog: tuple[Project, EventType, dict[str, FieldDefinition]]
) -> None:
    project, event_type, fields = catalog
    generate_events(
        sync_session,
        project.id,
        event_type.id,
        _analysis([f"tap-{i}" for i in range(200)], is_low=False),
        fields,
        event_group_rules=_TEMPLATES,
    )
    sync_session.commit()

    [event] = sync_session.execute(select(Event)).scalars()
    assert event.source_name is not None
    assert "${action" in event.source_name
    [context] = sync_session.execute(select(VariableValue)).scalars()
    assert context.event_id == event.id

    merged = merge_existing_events_for_group_rules(
        sync_session,
        project_id=project.id,
        event_type_ids=[event_type.id],
        event_group_rules=_TEMPLATES,
    )
    sync_session.commit()
    assert merged == 1
    [group] = sync_session.execute(select(Event)).scalars()
    assert group.source_name == "Templates"
