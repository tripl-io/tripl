"""Observed value contexts for rows "Update from main" creates.

Split out of ``_plan_branch_update_apply``. A ``VariableValue`` (variable,
event, field) is what a scan observed; it is not in the snapshot, so a row
rebuilt from the snapshot would come without main's. A branch opened now
copies them (``plan_branch_service._copy_main_into_new_branch``); so does the
update, for every row it creates.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload

from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.variable import Variable
from tripl.models.variable_value import VariableValue


async def copy_value_contexts(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    created: dict[str, list[tuple[Any, dict[str, Any]]]],
    find_events: Callable[[Iterable[uuid.UUID]], Awaitable[dict[uuid.UUID, uuid.UUID]]],
) -> None:
    """Main's observed ``VariableValue`` contexts for the rows this update created.

    A branch opened now would copy them (``_copy_main_into_new_branch``);
    the snapshot carries none, so a row rebuilt from it would otherwise
    have no observed values on the branch. A context is copied when its
    variable, event and field all have a branch row: the event by origin,
    the variable by source name, else name, the field by (type, name).

    The caller holds the branch and main locks, so every lookup is one query
    for all the contexts, never one per context.
    """
    event_rows = {uuid.UUID(str(item["id"])): row.id for row, item in created["event"]}
    variable_rows = {uuid.UUID(str(item["id"])): row.id for row, item in created["variable"]}
    if not event_rows and not variable_rows:
        return
    main_branch_id = (
        await session.scalar(select(Event.branch_id).where(Event.id.in_(list(event_rows))).limit(1))
        if event_rows
        else await session.scalar(
            select(Variable.branch_id).where(Variable.id.in_(list(variable_rows))).limit(1)
        )
    )
    if main_branch_id is None:
        return
    contexts = (
        await session.execute(
            select(
                VariableValue,
                Variable.source_name,
                Variable.name,
                EventType.name,
                FieldDefinition.name,
            )
            .join(Variable, Variable.id == VariableValue.variable_id)
            .join(FieldDefinition, FieldDefinition.id == VariableValue.field_definition_id)
            .join(EventType, EventType.id == FieldDefinition.event_type_id)
            .where(
                VariableValue.branch_id == main_branch_id,
                or_(
                    VariableValue.event_id.in_(list(event_rows)),
                    VariableValue.variable_id.in_(list(variable_rows)),
                ),
            )
            .options(lazyload(VariableValue.field_definition))
        )
    ).all()
    if not contexts:
        return
    by_source: dict[str, uuid.UUID] = {}
    by_name: dict[str, uuid.UUID] = {}
    for row_id, source_name, name in (
        await session.execute(
            select(Variable.id, Variable.source_name, Variable.name).where(
                Variable.branch_id == branch_id
            )
        )
    ).all():
        by_name[name] = row_id
        if source_name:
            by_source[source_name] = row_id
    branch_fields = {
        (type_name, field_name): field_id
        for field_id, type_name, field_name in (
            await session.execute(
                select(FieldDefinition.id, EventType.name, FieldDefinition.name)
                .join(EventType, EventType.id == FieldDefinition.event_type_id)
                .where(EventType.branch_id == branch_id)
            )
        ).all()
    }
    existing = {
        (variable_id, event_id, field_id)
        for variable_id, event_id, field_id in (
            await session.execute(
                select(
                    VariableValue.variable_id,
                    VariableValue.event_id,
                    VariableValue.field_definition_id,
                ).where(VariableValue.branch_id == branch_id)
            )
        ).all()
    }
    events = event_rows | await find_events(
        {context.event_id for context, *_ in contexts} - event_rows.keys()
    )
    for context, source_name, variable_name, type_name, field_name in contexts:
        variable_id = variable_rows.get(context.variable_id) or (
            by_source.get(source_name) if source_name else by_name.get(variable_name)
        )
        event_id = events.get(context.event_id)
        field_id = branch_fields.get((type_name, field_name))
        if variable_id is None or event_id is None or field_id is None:
            continue
        if (variable_id, event_id, field_id) in existing:
            continue
        existing.add((variable_id, event_id, field_id))
        session.add(
            VariableValue(
                id=uuid.uuid4(),
                project_id=project_id,
                branch_id=branch_id,
                variable_id=variable_id,
                event_id=event_id,
                field_definition_id=field_id,
                source_column=context.source_column,
                value_kind=context.value_kind,
                observed_count=context.observed_count,
                values=list(context.values or []),
                presence_rate=context.presence_rate,
            )
        )
    await session.flush()
