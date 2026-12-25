"""Reading a variable never loads its stored value contexts.

Contexts grow as events times variables. A reader that needs some of them asks
for those rows; one that needs the variable gets the variable alone.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.analyzers._event_generator_merge import (
    _merge_event_into_group,
    _reconcile_pending_variable_contexts,
)
from tripl.core.analyzers._event_generator_variables import build_variable_index
from tripl.core.analyzers._variable_value_drift import detect_variable_value_drifts
from tripl.core.property_drift import detect_event_property_drifts
from tripl.models import Base
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.project import Project
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.models.variable_value import VariableValue
from tripl.tests._sqlite import enable_sqlite_foreign_keys


@dataclass
class _World:
    session: Session
    project_id: uuid.UUID
    field_id: uuid.UUID
    variable_id: uuid.UUID
    source_id: uuid.UUID
    target_id: uuid.UUID
    # Stores a context of the same variable and takes part in no read below.
    bystander_id: uuid.UUID

    def event(self, event_id: uuid.UUID) -> Event:
        found = self.session.get(Event, event_id)
        assert found is not None
        return found


@pytest.fixture
def world() -> Iterator[_World]:
    engine = create_engine("sqlite:///:memory:")
    enable_sqlite_foreign_keys(engine)
    Base.metadata.create_all(engine)
    with sessionmaker(engine, expire_on_commit=False)() as session:
        project = Project(id=uuid.uuid4(), name="Contexts", slug="contexts", description="")
        session.add(project)
        session.flush()
        event_type = EventType(
            id=uuid.uuid4(), project_id=project.id, name="track", display_name="Track"
        )
        variable = Variable(
            id=uuid.uuid4(),
            project_id=project.id,
            name="locale",
            source_name="payload.locale",
            variable_type="string",
            allowed_values=["en"],
        )
        session.add_all([event_type, variable])
        session.flush()
        field = FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=event_type.id,
            name="payload",
            display_name="Payload",
            field_type="string",
        )
        events = [
            Event(id=uuid.uuid4(), project_id=project.id, event_type_id=event_type.id, name=name)
            for name in ("Source", "Target", "Bystander")
        ]
        session.add_all([field, *events])
        session.flush()
        for row in events:
            session.add_all(
                [
                    EventFieldValue(
                        id=uuid.uuid4(),
                        event_id=row.id,
                        field_definition_id=field.id,
                        value="${locale}",
                    ),
                    VariableValue(
                        id=uuid.uuid4(),
                        project_id=project.id,
                        variable_id=variable.id,
                        event_id=row.id,
                        field_definition_id=field.id,
                        source_column="payload",
                        values=["en"],
                    ),
                    VariableEventValueOverride(
                        id=uuid.uuid4(),
                        project_id=project.id,
                        variable_id=variable.id,
                        event_id=row.id,
                        required=True,
                    ),
                ]
            )
        session.commit()
        source, target, bystander = events
        built = _World(
            session=session,
            project_id=project.id,
            field_id=field.id,
            variable_id=variable.id,
            source_id=source.id,
            target_id=target.id,
            bystander_id=bystander.id,
        )
        session.expunge_all()
        yield built
    engine.dispose()


def _plain_select(world: _World) -> None:
    assert world.session.execute(select(Variable)).scalars().all()


def _by_primary_key(world: _World) -> None:
    assert world.session.get(Variable, world.variable_id) is not None


def _variable_index(world: _World) -> None:
    index = build_variable_index(world.session, project_id=world.project_id, branch_id=None)
    assert index.resolve("locale") is not None


def _value_drift(world: _World) -> None:
    found = detect_variable_value_drifts(
        world.session,
        project_id=world.project_id,
        branch_id=None,
        scan_config_id=None,
        contexts={
            (world.variable_id, world.source_id, world.field_id): {
                "values": ["xx"],
                "value_kind": "low",
                "observed_count": 1,
            }
        },
    )
    assert found == 1


def _property_drift(world: _World) -> None:
    found = detect_event_property_drifts(
        world.session,
        project_id=world.project_id,
        branch_id=None,
        scan_config_id=None,
        contexts={
            (world.variable_id, world.source_id, world.field_id): {"presence_rate": 0.1},
        },
        measured_events={world.source_id},
        json_columns={"payload"},
    )
    assert found == 1


def _pending_contexts_of_a_merged_event(world: _World) -> None:
    pending = {(world.variable_id, world.source_id, world.field_id): {"event_id": world.source_id}}
    _reconcile_pending_variable_contexts(
        world.session,
        pending=pending,
        source=world.event(world.source_id),
        target=world.event(world.target_id),
        cardinality_threshold=100,
    )
    assert list(pending) == [(world.variable_id, world.target_id, world.field_id)]


@pytest.fixture
def loaded_for() -> Iterator[list[uuid.UUID]]:
    """The event of every ``VariableValue`` row the ORM hydrates."""
    seen: list[uuid.UUID] = []

    def _on_load(row: VariableValue, _context: object) -> None:
        seen.append(row.event_id)

    event.listen(VariableValue, "load", _on_load)
    yield seen
    event.remove(VariableValue, "load", _on_load)


@pytest.mark.parametrize(
    "read",
    [
        _plain_select,
        _by_primary_key,
        _variable_index,
        _value_drift,
        _property_drift,
        _pending_contexts_of_a_merged_event,
    ],
)
def test_reading_a_variable_loads_none_of_its_contexts(
    world: _World, loaded_for: list[uuid.UUID], read: Callable[[_World], None]
) -> None:
    read(world)
    assert loaded_for == []


def test_a_group_merge_loads_the_contexts_of_its_two_events_only(
    world: _World, loaded_for: list[uuid.UUID]
) -> None:
    _merge_event_into_group(
        world.session,
        source=world.event(world.source_id),
        target=world.event(world.target_id),
        cardinality_threshold=100,
    )
    assert set(loaded_for) == {world.source_id, world.target_id}


def test_deleting_a_variable_still_deletes_every_context(world: _World) -> None:
    world.session.delete(world.session.get(Variable, world.variable_id))
    world.session.commit()
    assert world.session.execute(select(VariableValue)).scalars().all() == []
