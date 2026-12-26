"""Update a plan branch from main: a three-way merge of main INTO the branch.

Before this, a branch opened a minute before an unrelated edit to main read
"behind" for the rest of its life, and the only advice the product had was
"recreate the branch" — redo the work. The update brings main's changes onto
the branch instead, and asks the user to pick a value only where both sides
changed the same field: keep the branch's (``theirs``) or take main's
(``ours``). Afterwards the branch's base IS main, so the branch diff shows the
branch's own work and nothing else, and the next merge has nothing to refuse.

What overlaps and what gets written comes from ``plan_branch_three_way``,
which the conflicts endpoint reads too, so the list the user resolves is the
list the update applies. The writes themselves reuse the revert's snapshot
writers (``plan_branch_revert_service``): the revert writes the base's state
onto branch rows, the update writes main's.

One transaction, in the merge's lock order — the branch FOR UPDATE, then main
— so a merge or a plan write racing the update either lands first and is seen,
or waits. Nothing is written unless every conflict has a choice.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Iterable
from typing import NamedTuple

from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import cache
from tripl.models.plan_branch import PlanBranch
from tripl.models.plan_branch_merge_resolution import PlanBranchMergeResolution
from tripl.models.plan_revision import PlanRevision, PlanRevisionKind
from tripl.schemas.plan_branch import (
    BranchConflictsResponse,
    EntityChangeCount,
    UpdateBlocker,
    UpdateFromMainPreview,
    UpdateFromMainRequest,
    UpdateFromMainResult,
)
from tripl.services.plan.plan_branch_conflicts import (
    conflicts_response,
    is_behind,
    load_current_choices,
    merge_refusals,
    plan_with_choices,
    upsert_resolution,
)
from tripl.services.plan.plan_branch_locks import lock_branch_for_update, lock_main_plan_for_merge
from tripl.services.plan.plan_branch_lookup import ensure_main_branch_id
from tripl.services.plan.plan_branch_merge_photos import with_discussion_of
from tripl.services.plan.plan_branch_service import (
    _DIFF_COUNTED_STATUSES,
    _get_branch,
    _reject_main,
    _resolve_project,
    _to_detail,
)
from tripl.services.plan.plan_branch_sides import Sides, base_is_complete, read_sides
from tripl.services.plan.plan_branch_three_way import plan_three_way
from tripl.services.plan.plan_branch_three_way_model import ThreeWay
from tripl.services.plan.plan_branch_three_way_slots import build_slots
from tripl.services.plan.plan_branch_update_apply import apply_update_plan, entity_change_counts
from tripl.services.plan.plan_revision_service import plan_snapshot_hash
from tripl.services.search.search_service import refresh_committed_branch

logger = logging.getLogger(__name__)

# Module-level so a test can stand in for the writes (the constraint-race test).
_apply = apply_update_plan


class UpdateOutcome(NamedTuple):
    result: UpdateFromMainResult
    # How many conflict rows each choice settled, for the audit record.
    resolution_counts: dict[str, int]


async def refresh_derived(
    session: AsyncSession, slug: str, project_id: uuid.UUID, branch_ids: Iterable[uuid.UUID]
) -> None:
    """Drop the caches and refresh the search index behind a committed bulk branch write."""
    for prefix in (cache.prefix_event_types(project_id), cache.prefix_meta_fields(project_id)):
        await cache.delete_prefix(prefix)
    for branch_id in branch_ids:
        await refresh_committed_branch(
            session, project_id=project_id, branch_id=branch_id, slug=slug
        )


_INCOMPLETE_BASE_MESSAGE = (
    "This branch predates complete merge baselines, so it cannot be "
    "updated from main. Copy your changes to a new branch."
)


def _blockers(plan: ThreeWay) -> list[UpdateBlocker]:
    return [UpdateBlocker.model_validate(blocker) for blocker in plan.blockers]


async def preview_update(
    session: AsyncSession, slug: str, branch_id: uuid.UUID
) -> UpdateFromMainPreview:
    """What "Update from main" would bring, and which fields need a choice."""
    project = await _resolve_project(session, slug)
    branch = await _get_branch(session, project.id, branch_id)
    _reject_main(branch)
    main_branch_id = await ensure_main_branch_id(session, project.id)
    sides = await read_sides(session, project.id, branch, main_branch_id)
    main_hash = plan_snapshot_hash(sides.main)
    if sides.base is None or not base_is_complete(sides.base):
        # POST refuses such a base outright, so the preview says so up front
        # instead of offering choices that can never be applied.
        behind = sides.base is not None and is_behind(sides.base, sides.main)
        return UpdateFromMainPreview(
            behind=behind,
            updatable=False,
            blockers=[
                UpdateBlocker(kind="incomplete_base_snapshot", message=_INCOMPLETE_BASE_MESSAGE)
            ],
            base_revision_id=branch.base_revision_id,
            main_hash=main_hash,
            main_changes=[],
            conflicts=BranchConflictsResponse(
                entities=[], unresolved_count=0, behind=behind, updatable=False
            ),
        )
    plan, stored = await plan_with_choices(session, branch, sides)
    behind = is_behind(sides.base, sides.main)
    blockers = _blockers(plan)
    return UpdateFromMainPreview(
        behind=behind or plan.main_moved(),
        updatable=not blockers,
        blockers=blockers,
        base_revision_id=branch.base_revision_id,
        main_hash=main_hash,
        main_changes=entity_change_counts(plan.main_changes),
        conflicts=conflicts_response(
            plan.rows,
            stored,
            behind=behind or plan.main_moved(),
            merge_blocked=bool(merge_refusals(plan)),
        ),
    )


async def rebase_onto_main(
    session: AsyncSession,
    branch: PlanBranch,
    plan: ThreeWay,
    sides: Sides,
    *,
    user_id: uuid.UUID | None,
) -> tuple[list[EntityChangeCount], PlanRevision]:
    """Write ``plan`` onto the branch and make main its base, without committing.

    ``plan`` must have no unresolved row. The merge calls it too, to land the
    choices: with main as the base, what the branch still differs in is what
    the merge writes.
    """
    project_id, branch_id = branch.project_id, branch.id
    summary = f"Base snapshot for branch '{branch.name}' (updated from main)"
    applied = await _apply(
        session,
        project_id,
        branch_id,
        plan.ops,
        sides.main,
        origins_complete=branch.origin_ids_complete,
    )
    events = build_slots(
        "event",
        sides.base or {},
        sides.main,
        sides.branch,
        origins_complete=branch.origin_ids_complete,
        blockers=[],
    )
    revision = PlanRevision(
        project_id=project_id,
        created_by=user_id,
        summary=summary,
        kind=PlanRevisionKind.branch_base.value,
        branch_id=branch_id,
        payload=with_discussion_of(sides.main, events),
    )
    session.add(revision)
    await session.flush()
    branch.base_revision_id = revision.id
    # Every stored choice was made against the old base, which is gone.
    await session.execute(
        delete(PlanBranchMergeResolution).where(PlanBranchMergeResolution.branch_id == branch_id)
    )
    return applied, revision


async def update_from_main(
    session: AsyncSession,
    slug: str,
    branch_id: uuid.UUID,
    data: UpdateFromMainRequest,
    *,
    user_id: uuid.UUID | None,
) -> UpdateOutcome:
    project = await _resolve_project(session, slug)
    project_id = project.id
    branch = await lock_branch_for_update(session, project_id, branch_id)
    _reject_main(branch)
    if branch.status not in _DIFF_COUNTED_STATUSES:
        raise HTTPException(
            status_code=409, detail="Branch is merged/closed; there is nothing to update."
        )
    main_branch_id = await ensure_main_branch_id(session, project_id)
    # The merge's lock order: the branch above, main here, both to the commit.
    await lock_main_plan_for_merge(session, main_branch_id)
    sides = await read_sides(session, project_id, branch, main_branch_id)
    base = sides.base
    if base is None or not base_is_complete(base):
        raise HTTPException(
            status_code=409,
            detail={"incomplete_base_snapshot": True, "message": _INCOMPLETE_BASE_MESSAGE},
        )
    main_hash = plan_snapshot_hash(sides.main)
    if data.expected_main_hash is not None and data.expected_main_hash != main_hash:
        raise HTTPException(
            status_code=409,
            detail={
                "main_moved": True,
                "message": "Main changed again since this update was previewed.",
            },
        )

    # Plain locals BEFORE the first write: a failed flush expires every ORM
    # state, primary keys included (``_commit_merged_plan`` explains why).
    branch_row_id = branch.id
    origins_complete = branch.origin_ids_complete
    previous_base_id = branch.base_revision_id

    probe = plan_three_way(base, sides.main, sides.branch, origins_complete=origins_complete)
    if not (is_behind(base, sides.main) or probe.main_moved()):
        await session.commit()
        return UpdateOutcome(
            UpdateFromMainResult(
                updated=False,
                branch=await _to_detail(session, branch),
                applied=[],
                previous_base_revision_id=previous_base_id,
                base_revision_id=previous_base_id,
            ),
            {},
        )

    try:
        for resolution in data.resolutions:
            await upsert_resolution(session, branch_row_id, resolution, user_id)
        await session.flush()
        # The previewed choices count only for a caller who saw main as it is
        # now (the hash matched above); this call's own always do.
        choices = (
            await load_current_choices(session, branch_row_id, probe.rows)
            if data.expected_main_hash is not None
            else {}
        )
        choices.update(
            {(r.entity_type, r.entity_name, r.field_name): str(r.choice) for r in data.resolutions}
        )
    except HTTPException:
        await session.rollback()
        raise
    plan = plan_three_way(
        base, sides.main, sides.branch, origins_complete=origins_complete, resolutions=choices
    )
    if plan.blockers:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail={
                "update_blocked": [blocker.model_dump() for blocker in _blockers(plan)],
                "message": plan.blockers[0]["message"],
            },
        )
    if plan.unresolved:
        conflicts = conflicts_response(
            plan.rows,
            choices,
            behind=True,
            merge_blocked=bool(merge_refusals(plan)),
        )
        # The inline choices go with the refusal: nothing of this call stays.
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail={
                "unresolved_conflicts": plan.unresolved,
                "conflicts": conflicts.model_dump(mode="json"),
            },
        )

    try:
        applied, revision = await rebase_onto_main(session, branch, plan, sides, user_id=user_id)
        new_base_id = revision.id
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        logger.exception(
            "Update of branch %s from main was rejected by a database constraint", branch_row_id
        )
        raise HTTPException(
            status_code=409,
            detail={
                "update_constraint_violation": True,
                "message": (
                    "Updating this branch from main would break a uniqueness rule — most "
                    "often two rows ending up with the same name or the same scan "
                    "identity. Rename the clashing entity on the branch and try again."
                ),
            },
        ) from exc
    except HTTPException:
        await session.rollback()
        raise

    await session.refresh(branch)
    await refresh_derived(session, slug, project_id, [branch_row_id])

    choice_counts = Counter(
        choices[(row["entity_type"], row["name"], row["field"])] for row in plan.rows
    )
    return UpdateOutcome(
        UpdateFromMainResult(
            updated=True,
            branch=await _to_detail(session, branch),
            applied=applied,
            previous_base_revision_id=previous_base_id,
            base_revision_id=new_base_id,
        ),
        {"ours": choice_counts.get("ours", 0), "theirs": choice_counts.get("theirs", 0)},
    )
