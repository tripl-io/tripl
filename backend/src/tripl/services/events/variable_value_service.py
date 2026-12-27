from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from tripl.core.name_template import variable_tokens
from tripl.core.variable_retirement import tokens_of
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_meta_value import EventMetaValue
from tripl.models.field_definition import FieldDefinition
from tripl.models.variable import Variable
from tripl.models.variable_value import VariableValue, VariableValueKind
from tripl.schemas.variable import SUMMARY_EVENT_LIMIT, SUMMARY_VALUE_LIMIT, VariableEventRef
from tripl.services.events.property_events_service import get_listed_event_counts
from tripl.services.events.variable_value_drift_service import get_open_drift_counts
from tripl.services.plan.plan_branch_lookup import resolve_branch_id
from tripl.services.projects.project_lookup import resolve_project_id


def _extend_unique(target: list[str], values: Iterable[str], *, limit: int) -> None:
    """Append unseen entries from ``values`` to ``target`` up to ``limit``.

    Checks ``len(target) >= limit`` before iterating because this runs once per
    context row against a shared list; checking only after appending would add
    one extra item per call past the hard response cap.
    """
    if len(target) >= limit:
        return
    seen = set(target)
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        target.append(value)
        if len(target) >= limit:
            break


async def get_value_event_counts(
    session: AsyncSession,
    variables: list[Variable],
) -> dict[uuid.UUID, int]:
    """Count events per variable referencing its ``${token}`` in field or meta values.

    Reads each variable's own branch over both value tables using
    ``core.variable_retirement.tokens_of``, matching ``plan_project_retirement``
    so counted variables are never flagged unused.
    """
    by_branch: dict[tuple[uuid.UUID, uuid.UUID], list[Variable]] = defaultdict(list)
    for variable in variables:
        by_branch[(variable.project_id, variable.branch_id)].append(variable)
    counts: dict[uuid.UUID, int] = {}
    for (project_id, branch_id), group in by_branch.items():
        events_by_token: dict[str, set[uuid.UUID]] = defaultdict(set)
        for model in (EventFieldValue, EventMetaValue):
            rows = await session.execute(
                select(model.event_id, model.value)
                .join(Event, model.event_id == Event.id)
                .where(
                    Event.project_id == project_id,
                    Event.branch_id == branch_id,
                    model.value.contains("${"),
                )
            )
            for event_id, value in rows:
                for token in variable_tokens(value or ""):
                    events_by_token[token].add(event_id)
        for variable in group:
            events: set[uuid.UUID] = set()
            for token in tokens_of(variable):
                events |= events_by_token.get(token, set())
            counts[variable.id] = len(events)
    return counts


async def attach_variable_summaries(
    session: AsyncSession,
    variables: list[Variable],
) -> None:
    variable_ids = [variable.id for variable in variables]
    if not variable_ids:
        return

    # Joined to Event so the row's event-name preview ships with the list
    # instead of costing the client one /values request per variable.
    rows = await session.execute(
        select(VariableValue, Event.name)
        .join(Event, VariableValue.event_id == Event.id)
        .where(VariableValue.variable_id.in_(variable_ids))
    )
    contexts = rows.all()
    event_ids_by_variable: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    event_names_by_variable: dict[uuid.UUID, set[str]] = defaultdict(set)
    event_refs_by_variable: dict[uuid.UUID, set[tuple[str, uuid.UUID]]] = defaultdict(set)
    context_counts: dict[uuid.UUID, int] = defaultdict(int)
    low_counts: dict[uuid.UUID, int] = defaultdict(int)
    high_counts: dict[uuid.UUID, int] = defaultdict(int)
    sample_values: dict[uuid.UUID, list[str]] = defaultdict(list)

    for context, event_name in contexts:
        event_ids_by_variable[context.variable_id].add(context.event_id)
        event_names_by_variable[context.variable_id].add(event_name)
        event_refs_by_variable[context.variable_id].add((event_name, context.event_id))
        context_counts[context.variable_id] += 1
        if context.value_kind == VariableValueKind.low.value:
            low_counts[context.variable_id] += 1
        else:
            high_counts[context.variable_id] += 1
        _extend_unique(
            sample_values[context.variable_id],
            context.values or [],
            limit=SUMMARY_VALUE_LIMIT,
        )

    drift_counts = await get_open_drift_counts(session, variable_ids)
    listed_counts = await get_listed_event_counts(session, variables)
    value_counts = await get_value_event_counts(session, variables)

    # For ``excluded_from_scans`` variables, stored facts (contexts, samples,
    # event counts) stay accurate because the rows still exist for restore.
    # Only ``open_drift_count`` is zeroed: excluded variables no longer refresh
    # drifts or fire alerts in ``worker.tasks.metrics.signals``, though the
    # drift list endpoint still shows historical rows.
    for variable in variables:
        variable.event_count = len(event_ids_by_variable.get(variable.id, set()))  # type: ignore[attr-defined]
        variable.context_count = context_counts.get(variable.id, 0)  # type: ignore[attr-defined]
        # Event property list counts, independent of scan observations.
        listed, required = listed_counts.get(variable.id, (0, 0))
        variable.listed_event_count = listed  # type: ignore[attr-defined]
        variable.required_event_count = required  # type: ignore[attr-defined]
        # What the plan's own values name, apart from both of the above.
        variable.value_event_count = value_counts.get(variable.id, 0)  # type: ignore[attr-defined]
        variable.low_context_count = low_counts.get(variable.id, 0)  # type: ignore[attr-defined]
        variable.high_context_count = high_counts.get(variable.id, 0)  # type: ignore[attr-defined]
        variable.sample_values = sample_values.get(variable.id, [])  # type: ignore[attr-defined]
        variable.open_drift_count = (  # type: ignore[attr-defined]
            0 if variable.excluded_from_scans else drift_counts.get(variable.id, 0)
        )
        event_names = sorted(event_names_by_variable.get(variable.id, set()))
        variable.event_names = event_names[:SUMMARY_EVENT_LIMIT]  # type: ignore[attr-defined]
        # Two events can share a name (one per event type), so the refs are
        # keyed by id; sorted on (name, id) so the order is stable.
        variable.event_refs = [  # type: ignore[attr-defined]
            VariableEventRef(id=event_id, name=name)
            for name, event_id in sorted(
                event_refs_by_variable.get(variable.id, set()),
                key=lambda ref: (ref[0], str(ref[1])),
            )[:SUMMARY_EVENT_LIMIT]
        ]


async def list_variable_values(
    session: AsyncSession,
    slug: str,
    variable_id: uuid.UUID,
    branch_id: uuid.UUID | None = None,
) -> list[VariableValue]:
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    variable = await session.scalar(
        select(Variable).where(
            Variable.id == variable_id,
            Variable.project_id == project_id,
            Variable.branch_id == branch_id,
        )
    )
    if variable is None:
        raise HTTPException(status_code=404, detail="Property not found")

    rows = await session.execute(
        select(VariableValue)
        .join(Event, VariableValue.event_id == Event.id)
        .join(FieldDefinition, VariableValue.field_definition_id == FieldDefinition.id)
        .where(
            VariableValue.project_id == project_id,
            VariableValue.branch_id == branch_id,
            VariableValue.variable_id == variable_id,
        )
        .options(
            selectinload(VariableValue.variable),
            selectinload(VariableValue.event),
            selectinload(VariableValue.field_definition),
        )
        .order_by(Event.name.asc(), FieldDefinition.order.asc(), FieldDefinition.name.asc())
    )
    return list(rows.scalars().all())


async def attach_event_field_variable_values(
    session: AsyncSession,
    events: list[Event],
) -> None:
    event_ids = [event.id for event in events]
    if not event_ids:
        return

    rows = await session.execute(
        select(VariableValue)
        .where(VariableValue.event_id.in_(event_ids))
        .options(selectinload(VariableValue.variable))
    )
    contexts_by_field: dict[tuple[uuid.UUID, uuid.UUID], list[VariableValue]] = defaultdict(list)
    for context in rows.scalars().all():
        # Stamped onto the row because the popover renders CONTEXTS, and the flag
        # it needs lives one hop away on the Variable — a hop Pydantic's
        # ``from_attributes`` will not take on its own. The eager load above is
        # already paid for ``variable_name``, so this costs no extra query.
        context.excluded_from_scans = context.variable.excluded_from_scans  # type: ignore[attr-defined]
        contexts_by_field[(context.event_id, context.field_definition_id)].append(context)

    for event in events:
        for field_value in event.field_values:
            field_value.variable_values = contexts_by_field.get(  # type: ignore[attr-defined]
                (event.id, field_value.field_definition_id),
                [],
            )
