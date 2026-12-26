"""The scan and event health judge the same events, listings and variables."""

import uuid

import pytest
from sqlalchemy import update

from tripl.core.property_contracts import load_typed_properties
from tripl.models.event import Event, EventStatus
from tripl.models.event_type import EventType
from tripl.models.project import Project
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.services.events.event_health_service import _property_contract_expectations
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.tasks.metrics.property_contracts import property_contract_expectations_for


@pytest.mark.asyncio
async def test_both_readers_leave_out_archived_events_and_excluded_variables() -> None:
    async with TestSessionLocal() as session:
        project = Project(name="contracts", slug="contracts")
        session.add(project)
        await session.flush()
        types = [
            EventType(project_id=project.id, name=name, display_name=name)
            for name in ("track", "page", "bare")
        ]
        session.add_all(types)
        await session.flush()
        track, page, bare = (event_type.id for event_type in types)
        events = {
            name: Event(project_id=project.id, event_type_id=type_id, name=name)
            for name, type_id in (("buy", track), ("old", track), ("view", page), ("idle", bare))
        }
        # ``plan`` is listed by two types; the others drop out one way each.
        variables = {
            name: Variable(
                project_id=project.id,
                name=name,
                variable_type="string",
                allowed_values=["a"],
                bindings=[f"{column}.{name}"],
                excluded_from_scans=excluded,
            )
            for name, column, excluded in (
                ("plan", "props", False),
                ("muted", "props", True),
                ("country", "geo", False),
            )
        }
        session.add_all([*events.values(), *variables.values()])
        await session.flush()
        for event, listed in (
            ("buy", ("plan", "muted", "country")),
            ("old", ("country",)),
            ("view", ("plan",)),
        ):
            for name in listed:
                session.add(
                    VariableEventValueOverride(
                        project_id=project.id,
                        variable_id=variables[name].id,
                        event_id=events[event].id,
                        required=True,
                    )
                )
        await session.flush()
        await session.execute(
            update(Event)
            .where(Event.id == events["old"].id)
            .values(status=EventStatus.archived.value)
        )

        type_ids = [track, page, bare]
        health = await _property_contract_expectations(session, type_ids)

        async def scan(type_id: uuid.UUID, *columns: str) -> list[tuple[str, str]]:
            checks = await session.run_sync(
                property_contract_expectations_for, event_type_id=type_id, json_columns=columns
            )
            return [(check.field_name, check.drift_type) for check in checks]

        required_enum = ("required_null_violation", "enum_violation")
        plan = [("props.plan", kind) for kind in required_enum]
        country = [("geo.country", kind) for kind in required_enum]
        assert health == {track: [*country, *plan], page: plan}
        # Reading every JSON column, a scan checks what health scores.
        for type_id in type_ids:
            assert await scan(type_id, "props", "geo") == health.get(type_id, [])
        # A scan that read one column checks only its paths.
        assert await scan(track, "props") == plan
        assert await scan(track) == []
        properties = await session.run_sync(load_typed_properties, event_type_ids=type_ids)
        # The archived event does not count toward "every event requires it".
        assert {prop.type_event_count for props in properties.values() for prop in props} == {1}
