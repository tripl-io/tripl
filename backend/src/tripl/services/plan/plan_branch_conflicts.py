from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any, NamedTuple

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
from tripl.services.plan.plan_branch_lookup import ensure_main_branch_id
from tripl.services.plan.plan_branch_service import (
    _get_branch,
    _reject_main,
    _resolve_project,
)
from tripl.services.plan.plan_branch_sides import Sides, read_sides
from tripl.services.plan.plan_branch_three_way import plan_three_way
from tripl.services.plan.plan_branch_three_way_model import (
    MAIN_WINS_FIELDS,
    PRESENCE_FIELD,
    ThreeWay,
    comparable_field,
)
from tripl.services.plan.plan_entity_columns import CONFLICT_KEYS
from tripl.services.plan.plan_revision_service import (
    PLAN_SNAPSHOT_VERSION,
    compute_plan_diff_entries,
)

# Three-way merge comparison. ``base`` is main when the branch opened or was last
# updated from main (``PlanBranch.base_revision_id``). ``ours`` is current main
# and ``theirs`` the current branch. Conflicting changes need a choice of side.
# The merge then writes onto the main rows ``build_slots`` pairs, so they keep
# their ids and their metrics, photos and alerts.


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


def merge_refusals(plan: ThreeWay) -> list[dict[str, Any]]:
    """Entities the merge refuses regardless of choices, as ``{entity_type, name}`` dicts.

    Rows without a choice are in ``ThreeWay.unresolved``. Of the identity clashes
    only two variables with one name count: ``merge_only_overlaps`` already holds
    the event names both sides took, and the database's uniqueness constraints
    reject the ``source_name`` clashes that remain.
    """
    found = plan.merge_only_overlaps + [
        blocker
        for blocker in plan.blockers
        if blocker["kind"] == "ambiguous"
        or (blocker["entity_type"], blocker.get("field")) == ("variable", "name")
    ]
    keys = dict.fromkeys((item["entity_type"], item["name"]) for item in found)
    return [{"entity_type": entity_type, "name": name} for entity_type, name in keys]


ChoiceKey = tuple[str, str, str]


class MadeChoice(NamedTuple):
    """The side picked for a conflict, and main's value as it was picked against."""

    choice: str
    main_value_hash: str | None


Replan = Callable[[Mapping[ChoiceKey, str]], ThreeWay]


def choice_key(data: ResolutionCreate) -> ChoiceKey:
    return (data.entity_type, data.entity_name, data.field_name)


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


async def load_made_choices(
    session: AsyncSession, branch_id: uuid.UUID
) -> dict[ChoiceKey, MadeChoice]:
    """Every choice stored on the branch, current or not (``settle`` tells)."""
    stored = await _load_resolutions(session, branch_id)
    return {key: MadeChoice(str(r.choice), r.main_value_hash) for key, r in stored.items()}


def settle(
    first: ThreeWay, replan: Replan, made: Mapping[ChoiceKey, MadeChoice]
) -> tuple[ThreeWay, dict[ChoiceKey, str]]:
    """The plan with every choice of ``made`` that still counts, and those choices.

    A choice names a side, not a value: made against main's X, neither side of
    it answers for the Y main holds now, so the row reads as unresolved.
    ``first`` is the plan without choices. Keeping an event main deleted can
    raise a conflict ``first`` lacks, so rows are looked up until none is new.
    """
    plan, choices = first, dict[ChoiceKey, str]()
    seen: set[tuple[ChoiceKey, str]] = set()
    while True:
        seen |= main_value_hashes(plan.rows).items()
        current = {
            key: pick.choice for key, pick in made.items() if (key, pick.main_value_hash) in seen
        }
        if current == choices:
            return plan, choices
        plan, choices = replan(current), current


def replan_of(sides: Sides, *, origins_complete: bool) -> Replan:
    base = sides.base
    assert base is not None

    def replan(choices: Mapping[ChoiceKey, str]) -> ThreeWay:
        return plan_three_way(
            base,
            sides.main,
            sides.branch,
            origins_complete=origins_complete,
            resolutions=choices,
        )

    return replan


async def plan_with_choices(
    session: AsyncSession, branch: PlanBranch, sides: Sides
) -> tuple[ThreeWay, dict[tuple[str, str, str], str]]:
    """The branch's three-way plan with its current choices applied, and those choices.

    What the merge, its preview, the conflicts list and the update preview all
    read, so they agree on what is still open.
    """
    replan = replan_of(sides, origins_complete=branch.origin_ids_complete)
    return settle(replan({}), replan, await load_made_choices(session, branch.id))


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
    hashes = main_value_hashes(rows)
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
        key = (row["entity_type"], row["name"], row["field"])
        choice = resolutions.get(key)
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
                main_value_hash=hashes[key],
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


STALE_MAIN_VALUE_DETAIL: dict[str, Any] = {
    "main_moved": True,
    "message": (
        "Main changed since these conflicts were loaded. "
        "Review the updated values and choose again."
    ),
}


def validate_resolution(data: ResolutionCreate) -> None:
    """Refuse a resolution naming a field no conflict row can carry (422)."""
    allowed = {PRESENCE_FIELD, "name", *CONFLICT_KEYS[data.entity_type]} - MAIN_WINS_FIELDS
    if data.field_name not in allowed:
        raise HTTPException(
            status_code=422,
            detail=f"'{data.field_name}' is not a field of a {data.entity_type} conflict",
        )


def require_current_choices(
    picks: Mapping[ChoiceKey, MadeChoice],
    first: ThreeWay,
    replan: Replan,
    stored: Mapping[ChoiceKey, MadeChoice],
) -> None:
    """Refuse picks made against a value main no longer holds (409).

    The caller read the rows with some choices applied, which can raise and
    settle others (``settle``), so a pick is looked up in each plan it may come
    from: without choices, with the stored ones, with the picks too, and with
    every deletion of main's declined.
    """

    def views() -> Iterator[ThreeWay]:
        yield first
        yield settle(first, replan, stored)[0]
        yield settle(first, replan, {**stored, **picks})[0]
        yield replan({(r["entity_type"], r["name"], r["field"]): "theirs" for r in first.rows})

    unmatched = {(key, pick.main_value_hash) for key, pick in picks.items()}
    for view in views():
        unmatched -= main_value_hashes(view.rows).items()
        if not unmatched:
            return
    raise HTTPException(status_code=409, detail=STALE_MAIN_VALUE_DETAIL)


async def _require_current(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch: PlanBranch,
    items: Mapping[ChoiceKey, ResolutionCreate],
) -> None:
    """``require_current_choices`` against the plans as they are stored now."""
    main_branch_id = await ensure_main_branch_id(session, project_id)
    sides = await read_sides(session, project_id, branch, main_branch_id)
    if not sides.base:
        raise HTTPException(status_code=409, detail=STALE_MAIN_VALUE_DETAIL)
    replan = replan_of(sides, origins_complete=branch.origin_ids_complete)
    require_current_choices(
        {key: MadeChoice(data.choice, data.main_value_hash) for key, data in items.items()},
        replan({}),
        replan,
        await load_made_choices(session, branch.id),
    )


async def upsert_resolution(
    session: AsyncSession,
    branch_id: uuid.UUID,
    data: ResolutionCreate,
    user_id: uuid.UUID | None,
) -> PlanBranchMergeResolution:
    """Insert or overwrite one stored choice, already validated, without committing."""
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
        existing.main_value_hash = data.main_value_hash
        return existing
    resolution = PlanBranchMergeResolution(
        branch_id=branch_id,
        entity_type=data.entity_type,
        entity_name=data.entity_name,
        field_name=data.field_name,
        choice=data.choice,
        resolved_by=user_id,
        main_value_hash=data.main_value_hash,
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
    validate_resolution(data)
    await _require_current(session, project.id, branch, {choice_key(data): data})
    resolution = await upsert_resolution(session, branch.id, data, user_id)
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
    """Validate and upsert a batch of conflict choices atomically.

    Validates all items and checks every ``main_value_hash`` before writing.
    Duplicate keys keep the last choice and return one row. Uses a fixed query
    count: one snapshot read and one load of the stored choices to check the
    hashes, one bulk load of existing rows, one flush and one post-commit read.
    """
    project = await _resolve_project(session, slug)
    branch = await _get_branch(session, project.id, branch_id)
    _reject_main(branch)
    for data in items:
        validate_resolution(data)
    picks: dict[tuple[str, str, str], ResolutionCreate] = {}
    for data in items:
        picks[choice_key(data)] = data
    if not picks:
        return []
    await _require_current(session, project.id, branch, picks)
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
        row.main_value_hash = data.main_value_hash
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
