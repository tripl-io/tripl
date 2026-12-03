"""The plan export read from a merged plan's snapshot (tripl-cr5l.50).

``GET /plan/export?branch=…&merge_with_main=true`` exports the branch merged
into main as main is now (``plan_branch_merged_plan_service.merged_plan``).
That plan exists only as a snapshot payload, so everything the live export
reads from rows comes from the payload instead, the way a revision is read for
validation (``plan_validation_service.pinned_plan_snapshot`` and
``pinned_event_contexts``):

* event types, their fields and contracts, events, field values, variables
  and per-event overrides: the payload's, as validation reads them;
* the presentation columns the live export adds (an event type's and a field's
  ``display_name`` and ``description``, a field's ``order``, an event's
  ``description``, a variable's ``variable_type`` and ``json_schema``): the
  payload holds every one of them;
* an event type's naming rule: from the scan configs, by the type's id, as for
  a revision (a scan config is not plan content). A type the branch copied
  finds main's config through its main counterpart, one main added carries
  main's id.

One column is not in a snapshot at all: ``created_at``, the live read's
tie-break between event types (or events) at the same ``order``. The merged
plan is what main will hold after the merge, so a row is placed by the main
row it is (a type by name, an event by its origin id or its own main id) with
that row's ``created_at``; a row main does not hold yet goes after those, as
the merge will create it last. Without that, an export of the merged plan
would list rows tied on ``order`` in another order than main's export of the
same content, and its ``plan_hash`` would differ.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.plan_validation import STATUS_ARCHIVED
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.services._id_chunks import chunked
from tripl.services._plan_export_model import ExportPlan, FieldMeta, TypeMeta, VariableInfo
from tripl.services.plan_branch_service import ensure_main_branch_id
from tripl.services.plan_validation_service import (
    pinned_event_contexts,
    pinned_plan_snapshot,
)

# Where a row main does not hold yet sorts among rows at its ``order``: after
# every row main holds, as the merge will create it after them.
_ON_MAIN = 0
_NOT_ON_MAIN = 1


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _order(raw: Mapping[str, Any]) -> int:
    value = raw.get("order")
    return value if isinstance(value, int) else 0


async def _main_positions(
    session: AsyncSession, project_id: uuid.UUID, payload: Mapping[str, Any]
) -> tuple[dict[str, tuple[datetime, str]], dict[uuid.UUID, tuple[datetime, str]]]:
    """``created_at`` (and id) of main's rows: event types by name, events by id."""
    main_id = await ensure_main_branch_id(session, project_id)
    types = {
        row.name: (row.created_at, str(row.id))
        for row in (
            await session.execute(
                select(EventType.name, EventType.created_at, EventType.id).where(
                    EventType.project_id == project_id, EventType.branch_id == main_id
                )
            )
        ).all()
    }
    wanted = sorted(
        {
            found
            for raw in _dicts(payload.get("events"))
            if (found := _uuid(raw.get("origin_id") or raw.get("id"))) is not None
        }
    )
    events: dict[uuid.UUID, tuple[datetime, str]] = {}
    for chunk in chunked(wanted):
        for row in (
            await session.execute(
                select(Event.id, Event.created_at).where(
                    Event.id.in_(chunk), Event.branch_id == main_id
                )
            )
        ).all():
            events[row.id] = (row.created_at, str(row.id))
    return types, events


async def load_merged_export_plan(
    session: AsyncSession, *, project_id: uuid.UUID, payload: Mapping[str, Any]
) -> ExportPlan:
    """``plan_export_service.load_export_plan`` for a merged plan's snapshot ``payload``."""
    main_types, main_events = await _main_positions(session, project_id, payload)

    def type_order(type_id: uuid.UUID, raw: Mapping[str, Any]) -> Any:
        name = _text(raw.get("name"))
        on_main = main_types.get(name)
        if on_main is not None:
            return (_order(raw), _ON_MAIN, on_main[0], on_main[1], name)
        return (_order(raw), _NOT_ON_MAIN, datetime.min, name, str(type_id))

    def event_order(event_id: uuid.UUID, raw: Mapping[str, Any]) -> Any:
        main_row = _uuid(raw.get("origin_id") or event_id)
        on_main = main_events.get(main_row) if main_row is not None else None
        if on_main is not None:
            return (_order(raw), _ON_MAIN, on_main[0], on_main[1])
        return (_order(raw), _NOT_ON_MAIN, datetime.min, str(event_id))

    snapshot = await pinned_plan_snapshot(
        session,
        project_id=project_id,
        payload=payload,
        type_order=type_order,
        event_order=event_order,
    )
    exported_ids = [ev.id for ev in snapshot.events if ev.status != STATUS_ARCHIVED]
    contexts = pinned_event_contexts(
        payload, exported_ids, variable_tokens=snapshot.variable_tokens
    )

    type_meta: dict[uuid.UUID, TypeMeta] = {}
    for raw in _dicts(payload.get("event_types")):
        type_id = _uuid(raw.get("id"))
        if type_id is None:
            continue
        type_meta[type_id] = TypeMeta(
            display_name=_text(raw.get("display_name")),
            description=_text(raw.get("description")),
            fields={
                _text(fd.get("name")): FieldMeta(
                    display_name=_text(fd.get("display_name")),
                    description=_text(fd.get("description")),
                    order=_order(fd),
                )
                for fd in _dicts(raw.get("field_definitions"))
            },
        )
    event_descriptions = {
        event_id: description
        for raw in _dicts(payload.get("events"))
        if (event_id := _uuid(raw.get("id"))) is not None
        and (description := _text(raw.get("description")))
    }
    variables = sorted(
        (
            VariableInfo(
                id=variable_id,
                name=_text(raw.get("name")),
                allowed_values=tuple(str(v) for v in raw.get("allowed_values") or []),
                variable_type=str(raw.get("variable_type") or "string"),
                json_schema=raw.get("json_schema"),
            )
            for raw in _dicts(payload.get("variables"))
            if (variable_id := _uuid(raw.get("id"))) is not None
        ),
        # The live query's order: by name, then id.
        key=lambda var: (var.name, var.id),
    )
    return ExportPlan(
        snapshot=snapshot,
        contexts=contexts,
        type_meta=type_meta,
        event_descriptions=event_descriptions,
        variables=variables,
    )
