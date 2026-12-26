from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.plan_branch import PlanBranch
from tripl.models.plan_branch_merge_resolution import PlanBranchMergeResolution
from tripl.schemas.plan_branch import (
    BranchConflictsResponse,
    ConflictEntity,
    ConflictField,
    ResolutionCreate,
    ResolutionResponse,
)
from tripl.services._plan_branch_sides import Sides, read_sides
from tripl.services.plan_branch_service import (
    _get_branch,
    _reject_main,
    _resolve_project,
    ensure_main_branch_id,
)
from tripl.services.plan_entity_columns import CONFLICT_KEYS
from tripl.services.plan_revision_service import (
    PLAN_SNAPSHOT_VERSION,
    compute_plan_diff_entries,
    photos_without_comments,
)

if TYPE_CHECKING:
    from tripl.services._plan_branch_three_way_model import ThreeWay

# --- 3-way merge engine ---------------------------------------------------
#
# base   = snapshot of main at branch open (stored as PlanBranch.base_revision)
# ours   = current main snapshot
# theirs = current branch snapshot
#
# A conflict is "same entity changed on both sides" (vs base), and each needs a
# choice of side. The merge then applies theirs onto the main rows ``build_slots``
# pairs them with, by id first and by name second: a matched row keeps its live
# id, so attached runtime rows (metrics/photos/alerts) survive.

MAIN_WINS_FIELDS: frozenset[str] = frozenset({"order"})
"""Fields no one is asked about: where both sides changed one, main's stands.

``order`` is catalog position — cosmetic, and left out of the plan diff for
that reason. A move made on one side only still lands either way. It stays in
``CONFLICT_KEYS`` all the same: "Update from main" writes main's reorders
onto the branch only for fields it compares, a main-only reorder is still what
makes a branch behind, and an event-type reorder on the branch still asks its
owner. Every place that would otherwise turn a both-sides change of one of
these into a conflict — the three-way plan, which the merge's gate reads too,
and the merge's apply — reads this set, so the conflicts list, the update and the merge agree.
"""


def main_keeps(field: str, base_item: Mapping[str, Any] | None, main_value: Any) -> bool:
    """Whether the merge keeps main's ``field`` where the branch changed it too.

    ``base_item`` is the entity as the base had it, ``None`` where both sides
    added it. Only ``MAIN_WINS_FIELDS`` are kept, and only where main moved
    the value off the base as well: a move made on the branch alone lands.
    """
    if field not in MAIN_WINS_FIELDS:
        return False
    return base_item is None or main_value != base_item.get(field)


def _decided_keys(change_keys: tuple[str, ...] | list[str]) -> list[str]:
    """The change keys a both-sides edit can conflict on: all but main-wins."""
    return [key for key in change_keys if key not in MAIN_WINS_FIELDS]


def _flatten_fields(payload: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for et in payload.get("event_types", []):
        for fd in et.get("field_definitions", []):
            out.append({**fd, "_et": et["name"]})
    return out


def comparable_field(item: dict[str, Any], field: str) -> Any:
    """The part of a snapshot field that counts as a change to the plan.

    ``build_plan_snapshot`` nests each photo's comments inside the ``photos``
    subtree, so a comment used to read as "this event changed". That is not what
    a comment is — it is discussion hanging off the design, and it describes no
    part of the tracking plan. The consequence was worse than a noisy diff: a
    comment on main made the event conflict with the branch, an event conflict
    is not resolvable inline, and the branch became unmergeable while the
    conflicts endpoint reported nothing to resolve. Compare the
    attachments; leave the conversation out of it — including the ORDER the
    conversation gave them in the snapshot, which ``photos_without_comments``
    re-sorts away.
    """
    value = item.get(field)
    if field == "variable_type":
        # A variable's type is ``variable_type`` refined by ``json_schema``:
        # one value in two columns (see ``PLAN_ENTITY_FIELDS``).
        return {"variable_type": value, "json_schema": item.get("json_schema")}
    if field != "photos" or not isinstance(value, list):
        return value
    return photos_without_comments(value)


def _entity_changed(
    base_item: dict[str, Any] | None,
    new_item: dict[str, Any] | None,
    fields: tuple[str, ...] | list[str],
) -> bool:
    if (base_item is None) != (new_item is None):
        return True
    if base_item is None or new_item is None:
        return False
    return any(comparable_field(base_item, f) != comparable_field(new_item, f) for f in fields)


def conflicting_fields(
    base_item: dict[str, Any],
    ours_item: dict[str, Any],
    theirs_item: dict[str, Any],
    change_keys: tuple[str, ...] | list[str],
) -> list[str]:
    """The keys both sides moved off the base to two different values.

    For a row all three sides hold, key by key, so a caller can say WHICH keys
    of an entity clash (the merge preview does). ``MAIN_WINS_FIELDS`` never
    clash: main's value stands.
    """
    return [
        field
        for field in _decided_keys(change_keys)
        if comparable_field(ours_item, field) != comparable_field(base_item, field)
        and comparable_field(theirs_item, field) != comparable_field(base_item, field)
        and comparable_field(ours_item, field) != comparable_field(theirs_item, field)
    ]


def merge_refusals(plan: ThreeWay) -> list[dict[str, Any]]:
    """What the merge refuses whatever is chosen, one ``{entity_type, name}`` per entity.

    An ``identity_clash`` on a variable's NAME counts: the merge matches
    variables by name, so main's row and the branch's would be written into
    one. The other clashes are left to the uniqueness constraints. A conflict
    row without a choice is refused too: ``ThreeWay.unresolved`` lists those.
    """
    found = plan.merge_only_overlaps + [
        blocker
        for blocker in plan.blockers
        if blocker["kind"] == "ambiguous"
        or (blocker["entity_type"], blocker.get("field")) == ("variable", "name")
    ]
    keys = dict.fromkeys((item["entity_type"], item["name"]) for item in found)
    return [{"entity_type": entity_type, "name": name} for entity_type, name in keys]


async def _load_resolutions(
    session: AsyncSession, branch_id: uuid.UUID
) -> dict[tuple[str, str, str], PlanBranchMergeResolution]:
    rows = (
        (
            await session.execute(
                select(PlanBranchMergeResolution).where(
                    PlanBranchMergeResolution.branch_id == branch_id
                )
            )
        )
        .scalars()
        .all()
    )
    return {(r.entity_type, r.entity_name, r.field_name): r for r in rows}


def main_value_hash(*rows: Mapping[str, Any]) -> str:
    """Main's side of a choice's conflict rows, as the choice records what it was made against.

    A ``@presence`` row shows only that main holds the entity, so its content
    is hashed instead (``main_state``).
    """
    values = [
        json.dumps(
            row.get("main_state", row["ours"]), sort_keys=True, separators=(",", ":"), default=str
        )
        for row in rows
    ]
    return hashlib.sha256("\n".join(values).encode()).hexdigest()


def main_value_hashes(rows: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str, str], str]:
    """``main_value_hash`` per choice key, over every row the key names.

    Same-named entities share a key, and a choice settles all of their rows.
    """
    by_key: dict[tuple[str, str, str], list[Mapping[str, Any]]] = {}
    for row in rows:
        by_key.setdefault((row["entity_type"], row["name"], row["field"]), []).append(row)
    return {key: main_value_hash(*found) for key, found in by_key.items()}


async def load_current_choices(
    session: AsyncSession, branch_id: uuid.UUID, rows: Sequence[Mapping[str, Any]]
) -> dict[tuple[str, str, str], str]:
    """The stored choice for each conflict key, unless main changed since it was made.

    A choice names a side, not a value: made against main's X, neither side of
    it answers for the Y main holds now, so the row reads as unresolved.
    """
    stored = await _load_resolutions(session, branch_id)
    return {
        key: str(stored[key].choice)
        for key, main_hash in main_value_hashes(rows).items()
        if key in stored and stored[key].main_value_hash == main_hash
    }


async def plan_with_choices(
    session: AsyncSession, branch: PlanBranch, sides: Sides
) -> tuple[ThreeWay, dict[tuple[str, str, str], str]]:
    """The branch's three-way plan with its current choices applied, and those choices.

    What the merge, its preview, the conflicts list and the update preview all
    read, so they agree on what is still open.
    """
    # Local import: the three-way module imports this one.
    from tripl.services._plan_branch_three_way import plan_three_way

    assert sides.base is not None
    plan = plan_three_way(
        sides.base, sides.main, sides.branch, origins_complete=branch.origin_ids_complete
    )
    choices = await load_current_choices(session, branch.id, plan.rows)
    if choices:
        plan = plan_three_way(
            sides.base,
            sides.main,
            sides.branch,
            origins_complete=branch.origin_ids_complete,
            resolutions=choices,
        )
    return plan, choices


def detect_field_conflicts(
    base: dict[str, Any],
    main: dict[str, Any],
    branch: dict[str, Any],
    *,
    origins_complete: bool,
) -> list[dict[str, Any]]:
    """Every field both main and the branch changed since the base, all six types.

    One row per ``(entity, field)``: ``{entity_type, name, parent, label, field,
    base, ours, theirs, dependents}``. ``field`` is ``@presence`` where one side
    deleted what the other changed, and an entity both sides added under one
    key reports its differing fields with ``base=None``.
    """
    # Local import: the three-way module imports this one.
    from tripl.services._plan_branch_three_way import plan_three_way

    return plan_three_way(base, main, branch, origins_complete=origins_complete).rows


def conflicts_response(
    rows: list[dict[str, Any]],
    resolutions: dict[tuple[str, str, str], str],
    *,
    behind: bool,
    merge_blocked: bool,
    updatable: bool = True,
) -> BranchConflictsResponse:
    """Conflict rows grouped per entity, each with the choice already made for it.

    Same-named entities share a group and a choice, so a field can be listed
    more than once: every row the choice would settle is shown.
    """
    by_entity: dict[tuple[str, str], ConflictEntity] = {}
    unresolved = 0
    for row in rows:
        entity_key = (row["entity_type"], row["name"])
        entity = by_entity.get(entity_key)
        if entity is None:
            entity = ConflictEntity(
                entity_type=row["entity_type"],
                name=row["name"],
                parent=row.get("parent"),
                label=row.get("label") or row["name"],
                added_on_both=bool(row.get("added_on_both")),
                fields=[],
            )
            by_entity[entity_key] = entity
        choice = resolutions.get((row["entity_type"], row["name"], row["field"]))
        if choice is None:
            unresolved += 1
        entity.fields.append(
            ConflictField(
                field=row["field"],
                base=row["base"],
                ours=row["ours"],
                theirs=row["theirs"],
                choice=choice,
                dependents=row.get("dependents", 0),
            )
        )
    order = {
        name: index
        for index, name in enumerate(
            ("event_type", "meta_field", "variable", "field_definition", "event", "relation")
        )
    }
    entities = sorted(
        by_entity.values(),
        key=lambda entity: (order.get(entity.entity_type, 99), entity.parent or "", entity.name),
    )
    return BranchConflictsResponse(
        entities=entities,
        unresolved_count=unresolved,
        behind=behind,
        overlap_count=len(entities),
        merge_blocked=merge_blocked,
        updatable=updatable,
    )


def is_behind(base: dict[str, Any], main: dict[str, Any]) -> bool:
    """Main changed since the base: the list's ``behind_base`` test, verbatim."""
    return bool(compute_plan_diff_entries(base, main, origins_complete=True))


async def get_branch_conflicts(
    session: AsyncSession, slug: str, branch_id: uuid.UUID
) -> BranchConflictsResponse:
    project = await _resolve_project(session, slug)
    branch = await _get_branch(session, project.id, branch_id)
    _reject_main(branch)

    main_branch_id = await ensure_main_branch_id(session, project.id)
    sides = await read_sides(session, project.id, branch, main_branch_id)
    if not sides.base:
        # A legacy branch with no base has no third side to compare against.
        return BranchConflictsResponse(entities=[], unresolved_count=0, updatable=False)

    plan, choices = await plan_with_choices(session, branch, sides)
    return conflicts_response(
        plan.rows,
        choices,
        # Any change of main's the update would bring, cosmetic ones included
        # (a display name, an order): the preview's and the POST's own test,
        # so a merge blocked by such an overlap still offers the update.
        behind=is_behind(sides.base, sides.main) or plan.main_moved(),
        merge_blocked=bool(merge_refusals(plan)),
        # A base older than complete merge baselines can never be updated.
        # Other blockers (``UpdateFromMainPreview.blockers``) are left to the
        # update dialog, which names them and what to do about each.
        updatable=sides.base.get("snapshot_version") == PLAN_SNAPSHOT_VERSION,
    )


def validate_resolution(data: ResolutionCreate) -> None:
    """Refuse a resolution naming a field no conflict row can carry (422)."""
    from tripl.services._plan_branch_three_way_model import PRESENCE_FIELD

    allowed = {PRESENCE_FIELD, "name", *CONFLICT_KEYS[data.entity_type]}
    if data.field_name not in allowed:
        raise HTTPException(
            status_code=422,
            detail=f"'{data.field_name}' is not a field of a {data.entity_type} conflict",
        )


async def _main_value_hashes(
    session: AsyncSession, project_id: uuid.UUID, branch: PlanBranch
) -> dict[tuple[str, str, str], str]:
    """``main_value_hash`` of every conflict the branch has with main right now."""
    main_branch_id = await ensure_main_branch_id(session, project_id)
    sides = await read_sides(session, project_id, branch, main_branch_id)
    if not sides.base:
        return {}
    rows = detect_field_conflicts(
        sides.base, sides.main, sides.branch, origins_complete=branch.origin_ids_complete
    )
    return main_value_hashes(rows)


async def upsert_resolution(
    session: AsyncSession,
    branch_id: uuid.UUID,
    data: ResolutionCreate,
    user_id: uuid.UUID | None,
    *,
    main_value_hash: str | None = None,
) -> PlanBranchMergeResolution:
    """Insert or overwrite one stored choice, without committing.

    Without ``main_value_hash`` the choice never settles a merge
    (``load_current_choices``): "Update from main" reads its own inside the
    call that stores them.
    """
    validate_resolution(data)
    existing = await session.scalar(
        select(PlanBranchMergeResolution).where(
            PlanBranchMergeResolution.branch_id == branch_id,
            PlanBranchMergeResolution.entity_type == data.entity_type,
            PlanBranchMergeResolution.entity_name == data.entity_name,
            PlanBranchMergeResolution.field_name == data.field_name,
        )
    )
    if existing is not None:
        existing.choice = data.choice
        existing.resolved_by = user_id
        existing.main_value_hash = main_value_hash
        return existing
    resolution = PlanBranchMergeResolution(
        branch_id=branch_id,
        entity_type=data.entity_type,
        entity_name=data.entity_name,
        field_name=data.field_name,
        choice=data.choice,
        resolved_by=user_id,
        main_value_hash=main_value_hash,
    )
    session.add(resolution)
    return resolution


async def save_resolution(
    session: AsyncSession,
    slug: str,
    branch_id: uuid.UUID,
    data: ResolutionCreate,
    user_id: uuid.UUID | None,
) -> ResolutionResponse:
    project = await _resolve_project(session, slug)
    branch = await _get_branch(session, project.id, branch_id)
    _reject_main(branch)
    hashes = await _main_value_hashes(session, project.id, branch)
    resolution = await upsert_resolution(
        session,
        branch.id,
        data,
        user_id,
        main_value_hash=hashes.get((data.entity_type, data.entity_name, data.field_name)),
    )
    await session.commit()
    await session.refresh(resolution)
    return ResolutionResponse.model_validate(resolution)


async def save_resolutions(
    session: AsyncSession,
    slug: str,
    branch_id: uuid.UUID,
    items: list[ResolutionCreate],
    user_id: uuid.UUID | None,
) -> list[ResolutionResponse]:
    """Store many choices at once, all or none.

    Every item is validated before anything is written, so one bad field name
    saves nothing. A key named twice keeps its last choice, and one row per
    key is returned. The batch costs a fixed number of queries whatever its
    size: the plan snapshots are read once, for the main values the choices are
    made against, one SELECT loads the stored rows the batch names, one flush writes
    the inserts and updates, and one SELECT after the commit reads the rows
    back with their timestamps.
    """
    project = await _resolve_project(session, slug)
    branch = await _get_branch(session, project.id, branch_id)
    _reject_main(branch)
    for data in items:
        validate_resolution(data)
    picks: dict[tuple[str, str, str], ResolutionCreate] = {}
    for data in items:
        picks[(data.entity_type, data.entity_name, data.field_name)] = data
    if not picks:
        return []
    hashes = await _main_value_hashes(session, project.id, branch)
    names = {name for _, name, _ in picks}
    stored = await session.scalars(
        select(PlanBranchMergeResolution).where(
            PlanBranchMergeResolution.branch_id == branch.id,
            PlanBranchMergeResolution.entity_name.in_(names),
        )
    )
    existing = {(row.entity_type, row.entity_name, row.field_name): row for row in stored}
    saved: dict[tuple[str, str, str], PlanBranchMergeResolution] = {}
    for key, data in picks.items():
        row = existing.get(key)
        if row is None:
            row = PlanBranchMergeResolution(
                branch_id=branch.id,
                entity_type=data.entity_type,
                entity_name=data.entity_name,
                field_name=data.field_name,
                choice=data.choice,
                resolved_by=user_id,
            )
            session.add(row)
        else:
            row.choice = data.choice
            row.resolved_by = user_id
        row.main_value_hash = hashes.get(key)
        saved[key] = row
    await session.flush()
    ids = [row.id for row in saved.values()]
    await session.commit()
    fresh = await session.scalars(
        select(PlanBranchMergeResolution)
        .where(PlanBranchMergeResolution.id.in_(ids))
        .execution_options(populate_existing=True)
    )
    by_id = {row.id: row for row in fresh}
    return [ResolutionResponse.model_validate(by_id[row_id]) for row_id in ids]


async def delete_resolution(
    session: AsyncSession,
    slug: str,
    branch_id: uuid.UUID,
    resolution_id: uuid.UUID,
) -> None:
    project = await _resolve_project(session, slug)
    branch = await _get_branch(session, project.id, branch_id)
    _reject_main(branch)
    resolution = await session.get(PlanBranchMergeResolution, resolution_id)
    if resolution is None or resolution.branch_id != branch.id:
        raise HTTPException(status_code=404, detail="Resolution not found")
    await session.delete(resolution)
    await session.commit()
