"""``GET /branches/{id}/merge-preview/event``: one event as main will hold it after the merge.

Reads the three sides once, asks the merge's own gate and refusals, and hands
the rest to the pure projection in ``plan_merge_preview``. A module of its
own because ``plan_branch_conflicts`` and ``plan_branch_merge_service`` both
import ``plan_branch_service`` at module level, so the service cannot import
them back.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.plan_branch import BranchStatus
from tripl.schemas.plan_branch import MergedEventPreview, MergedValue
from tripl.services.plan.plan_branch_conflicts import (
    is_behind,
    merge_refusals,
    plan_with_choices,
)
from tripl.services.plan.plan_branch_lookup import ensure_main_branch_id
from tripl.services.plan.plan_branch_merge_apply import in_row_order, row_places
from tripl.services.plan.plan_branch_service import (
    _get_branch,
    _reject_main,
    _resolve_project,
)
from tripl.services.plan.plan_branch_sides import read_sides, require_complete_base
from tripl.services.plan.plan_branch_three_way_apply import apply_ops
from tripl.services.plan.plan_branch_three_way_model import PRESENCE_FIELD
from tripl.services.plan.plan_merge_preview import (
    AmbiguousEvent,
    EventNotFound,
    EventTarget,
    MergedEventProjection,
    project_merged_event,
)

_LANDED = (BranchStatus.merged.value, BranchStatus.closed.value)


def _entities(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    keys = dict.fromkeys((row["entity_type"], row["name"]) for row in rows)
    return [{"entity_type": entity_type, "name": name} for entity_type, name in keys]


def _with_main_moved(landed: MergedEventPreview, sides: MergedEventPreview) -> MergedEventPreview:
    """``landed`` with the ``main_moved`` marks of ``sides``, matched by row key.

    ``landed`` was projected with main as its base, which nothing on main has
    moved off; only the projection over the real base knows what main changed.
    """

    def values(landed_rows: list[MergedValue], rows: list[MergedValue]) -> list[MergedValue]:
        moved = {row.key for row in rows if row.main_moved}
        return [row.model_copy(update={"main_moved": row.key in moved}) for row in landed_rows]

    moved_properties = {prop.name for prop in sides.properties if prop.main_moved}
    return landed.model_copy(
        update={
            "attributes": values(landed.attributes, sides.attributes),
            "field_values": values(landed.field_values, sides.field_values),
            "meta_values": values(landed.meta_values, sides.meta_values),
            "tags": values(landed.tags, sides.tags),
            "properties": [
                prop.model_copy(update={"main_moved": prop.name in moved_properties})
                for prop in landed.properties
            ],
        }
    )


async def merge_preview_event(
    session: AsyncSession,
    slug: str,
    branch_id: uuid.UUID,
    *,
    event_id: uuid.UUID | None = None,
    event_type: str | None = None,
    event_name: str | None = None,
) -> MergedEventPreview:
    """The event by any side's id, or by ``(event_type, event_name)`` on any side.

    Refuses as the merge would: 409 ``incomplete_base_snapshot`` with the
    merge's own detail for a base the merge cannot read. 409 ``branch_not_open``
    for a merged or closed branch, where main already holds the answer, and 409
    ``ambiguous_event`` for a namesake the merge cannot place.
    """
    project = await _resolve_project(session, slug)
    branch = await _get_branch(session, project.id, branch_id)
    _reject_main(branch)
    if branch.status in _LANDED:
        raise HTTPException(
            status_code=409,
            detail={
                "branch_not_open": True,
                "message": "This branch has landed; main already holds the result.",
            },
        )
    main_branch_id = await ensure_main_branch_id(session, project.id)
    sides = await read_sides(session, project.id, branch, main_branch_id)
    require_complete_base(sides.base)
    assert sides.base is not None
    base, main, branch_payload = sides.base, sides.main, sides.branch

    plan, choices = await plan_with_choices(session, branch, sides)
    origins_complete = branch.origin_ids_complete
    places = {} if origins_complete else await row_places(session, project.id, branch_id)
    branch_payload = in_row_order(branch_payload, places)
    # An event-type attribute changes nothing the event itself shows, so an
    # open one stops the merge without being this event's conflict.
    open_rows = [
        row
        for row in plan.unresolved
        if row["entity_type"] != "event_type" or row["field"] == PRESENCE_FIELD
    ]
    blocking = _entities([*merge_refusals(plan), *open_rows])
    elsewhere = len(plan.unresolved) - len(open_rows)

    target = (
        EventTarget(id=str(event_id))
        if event_id is not None
        else EventTarget(key=(event_type or "", event_name or ""))
    )

    def merged_event(
        base: dict[str, Any],
        branch_side: dict[str, Any],
        target: EventTarget,
    ) -> MergedEventProjection:
        return project_merged_event(
            base,
            main,
            branch_side,
            target=target,
            origins_complete=origins_complete,
            blocking=blocking,
        )

    def projected() -> MergedEventProjection:
        projection = merged_event(base, branch_payload, target)
        now = projection.preview
        if choices and not now.blocked:
            # The merge lands the choices on the branch first, and any of them
            # can respell what this event refers to: read it off the branch as
            # the merge leaves it, with main as its base, by the id a rename
            # leaves alone. Gone from there, main's deletion was chosen.
            landing = in_row_order(
                apply_ops(branch_payload, main, plan.ops, origins_complete=origins_complete),
                places,
            )
            with contextlib.suppress(EventNotFound):
                landed = merged_event(main, landing, EventTarget(id=now.ref_id))
                shown = _with_main_moved(landed.preview, now)
                # An event the choices recreate is not on the branch yet.
                projection = landed._replace(
                    preview=shown.model_copy(update={"event_id": now.event_id})
                )
        return projection

    try:
        projection = await asyncio.to_thread(projected)
    except EventNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AmbiguousEvent as exc:
        raise HTTPException(
            status_code=409, detail={"ambiguous_event": True, "message": str(exc)}
        ) from exc

    return projection.preview.model_copy(
        update={
            "behind_base": is_behind(base, main),
            "branch_merge_blocked": bool(blocking) or elsewhere > 0,
            "other_blocking_count": len(blocking) - len(projection.matched_blocking) + elsewhere,
        }
    )
