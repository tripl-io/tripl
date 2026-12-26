from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any, NamedTuple

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import cache, extensions
from tripl.core.plan_policy import PlanPolicyContext, blocking, refusal_detail
from tripl.jobs.catalog import CREATE_IMPLEMENTATION_TICKET
from tripl.jobs.queue import enqueue_now
from tripl.models.event import Event
from tripl.models.event_photo_comment import EventPhotoComment
from tripl.models.event_type import EventType
from tripl.models.event_type_owner import EventTypeOwner
from tripl.models.plan_branch import BranchStatus, PlanBranch
from tripl.models.plan_branch_approval import PlanBranchApproval
from tripl.models.plan_branch_reviewer import PlanBranchReviewer
from tripl.models.plan_revision import PlanRevision, PlanRevisionKind
from tripl.models.project import Project
from tripl.models.project_tracker_config import ProjectTrackerConfig
from tripl.models.subscription import Subscription
from tripl.models.user import User
from tripl.schemas.plan_branch import PlanBranchDetailResponse
from tripl.services.events.event_photo_service import BlobRef, delete_unreferenced_blobs
from tripl.services.events.event_type_owner_service import load_owner_user_ids
from tripl.services.notifications import notification_service, subscription_service
from tripl.services.plan import plan_change_feed_service
from tripl.services.plan.branch_counterparts import main_counterparts
from tripl.services.plan.branch_event_threads import move_event_threads
from tripl.services.plan.plan_branch_conflicts import (
    _entity_changed,
    merge_refusals,
    plan_with_choices,
)
from tripl.services.plan.plan_branch_landing import plan_merge
from tripl.services.plan.plan_branch_locks import (
    is_retryable,
    lock_branch_for_update,
    lock_main_plan_for_merge,
    lock_variables_for_merge,
)
from tripl.services.plan.plan_branch_lookup import ensure_main_branch_id
from tripl.services.plan.plan_branch_merge_apply import (
    _MergeApplier,
    constraint_violation,
    in_row_order,
    refuse_merge,
    row_places,
)
from tripl.services.plan.plan_branch_service import (
    _reject_main,
    _resolve_project,
    _to_detail,
)
from tripl.services.plan.plan_branch_sides import (
    Sides,
    read_base,
    read_sides,
    require_complete_base,
)
from tripl.services.plan.plan_branch_three_way_model import ThreeWay
from tripl.services.plan.plan_branch_update_apply import apply_update_plan
from tripl.services.plan.plan_branch_update_service import rebase_onto_main
from tripl.services.plan.plan_entity_columns import CONFLICT_KEYS
from tripl.services.plan.plan_revision_service import (
    build_plan_snapshot,
    plan_snapshot_hash,
)
from tripl.services.projects import project_access
from tripl.services.projects.project_branch_settings_service import read_branch_merge_policy
from tripl.services.projects.project_links import project_link
from tripl.services.search import search_service

logger = logging.getLogger(__name__)


async def _load_fresh_approver_ids(
    session: AsyncSession,
    *,
    branch_id: uuid.UUID,
    current_plan_hash: str,
) -> tuple[set[uuid.UUID], int]:
    """Return ``(fresh_user_ids, stale_count)`` for approvals matching ``current_plan_hash``.

    Approvals with a mismatched or NULL hash are counted as stale; approvals
    whose user was deleted (NULL ``user_id``) are ignored.
    """
    approvals = await session.execute(
        select(PlanBranchApproval.user_id, PlanBranchApproval.plan_hash).where(
            PlanBranchApproval.branch_id == branch_id
        )
    )
    fresh: set[uuid.UUID] = set()
    stale = 0
    for user_id, plan_hash in approvals.all():
        if user_id is None:
            continue
        if plan_hash == current_plan_hash:
            fresh.add(user_id)
        else:
            stale += 1
    return fresh, stale


async def _check_min_approvals(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch: PlanBranch,
    current_plan_hash: str,
) -> None:
    """Raise 409 unless enough current project editors have fresh approvals on ``branch``.

    Excludes ``branch.created_by`` when ``block_self_approval`` is enabled even
    if the approval predates that setting, and excludes users who lost editor
    access.
    """
    policy = await read_branch_merge_policy(session, project_id)
    if policy.min_approvals <= 0:
        return

    approver_ids, stale_count = await _load_fresh_approver_ids(
        session, branch_id=branch.id, current_plan_hash=current_plan_hash
    )
    if policy.block_self_approval and branch.created_by is not None:
        approver_ids.discard(branch.created_by)
    # Approval rows outlive their holder's access (removal, demotion to viewer);
    # only someone who could approve today counts toward the quota.
    editor_ids = await project_access.editors_among(session, project_id, approver_ids)
    lost_access_count = len(approver_ids - editor_ids)

    if len(editor_ids) < policy.min_approvals:
        raise HTTPException(
            status_code=409,
            detail={
                "insufficient_approvals": {
                    "required": policy.min_approvals,
                    "current": len(editor_ids),
                    "stale": stale_count,
                    # Fresh approvals that stopped counting because their
                    # holder can no longer edit the project, so the merge
                    # error can say why the quota fell short.
                    "lost_access": lost_access_count,
                }
            },
        )


async def _event_thread_twins(
    session: AsyncSession, *, project_id: uuid.UUID, branch_id: uuid.UUID
) -> dict[uuid.UUID, uuid.UUID | None]:
    """Map thread-holding branch event ids to their current main twin id (or None).

    Must run before merge writes so threads follow the ``main_counterparts``
    twin used by ``event_comment_service.event_thread`` instead of splitting
    onto a newly created main row. Scales with commented branch events.
    """
    anchored_ids = set(
        (
            await session.execute(
                select(EventPhotoComment.event_id)
                .join(Event, Event.id == EventPhotoComment.event_id)
                .where(
                    Event.project_id == project_id,
                    Event.branch_id == branch_id,
                    EventPhotoComment.photo_id.is_(None),
                )
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    if not anchored_ids:
        return {}
    anchored = (
        (await session.execute(select(Event).where(Event.id.in_(anchored_ids)))).scalars().all()
    )
    twins = await main_counterparts(session, project_id=project_id, events=anchored)
    return {row.id: twins[row.id].id if row.id in twins else None for row in anchored}


async def _move_event_subscriptions_to_main(
    session: AsyncSession, *, landed_by_branch_event_id: dict[uuid.UUID, uuid.UUID]
) -> None:
    """Re-key ``event`` subscriptions from branch rows onto their landed main rows.

    Muted subscriptions move too, so a mute survives the merge. Only events with
    a subscription are passed on, so work scales with watched events, not
    catalog size.
    """
    if not landed_by_branch_event_id:
        return
    watched = set(
        (
            await session.scalars(
                select(Subscription.entity_id)
                .where(
                    Subscription.entity_type == subscription_service.EVENT,
                    Subscription.entity_id.in_(list(landed_by_branch_event_id)),
                )
                .distinct()
            )
        ).all()
    )
    await subscription_service.rekey_event_subscriptions(
        session,
        target_by_event_id={
            event_id: target_id
            for event_id, target_id in landed_by_branch_event_id.items()
            if event_id in watched
        },
    )


async def _hand_over_event_discussions(
    session: AsyncSession,
    *,
    thread_twins: dict[uuid.UUID, uuid.UUID | None],
    landed: dict[uuid.UUID, uuid.UUID],
    deleted: set[uuid.UUID],
) -> None:
    """Move each branch event's discussion thread and subscriptions onto main.

    Prefers the pre-merge ``thread_twins`` row when not in ``deleted``, falling
    back to ``landed``. Rows that landed nowhere keep their thread on the branch
    row. Moves rows directly rather than merging three ways.
    """
    thread_targets: dict[uuid.UUID, uuid.UUID] = {}
    for branch_event_id, twin_id in thread_twins.items():
        if twin_id is not None and twin_id not in deleted:
            thread_targets[branch_event_id] = twin_id
        elif branch_event_id in landed:
            thread_targets[branch_event_id] = landed[branch_event_id]
    await move_event_threads(session, target_by_event_id=thread_targets)
    # ``move_event_threads`` moved the subscriptions of the events it was given.
    # Move those of the other landed events here.
    await _move_event_subscriptions_to_main(
        session,
        landed_by_branch_event_id={
            branch_event_id: main_event_id
            for branch_event_id, main_event_id in landed.items()
            if branch_event_id not in thread_targets
        },
    )


async def _lock_written_variables(
    session: AsyncSession,
    base: dict[str, Any],
    main: dict[str, Any],
    branch: dict[str, Any],
) -> None:
    """Wait for a scan updating a variable this merge writes, before any event is held."""
    sides = [{"variables": side.get("variables", [])} for side in (base, main, branch)]
    ops = [op for op in plan_merge(*sides, origins_complete=True).ops if op.branch is not None]
    await lock_variables_for_merge(
        session,
        [uuid.UUID(op.branch["id"]) for op in ops if op.branch is not None],
        moves_keys=any(op.kind == "delete" or {"name", "source_name"} & {*op.fields} for op in ops),
    )


async def _apply_merge(
    session: AsyncSession,
    project_id: uuid.UUID,
    main_branch_id: uuid.UUID,
    branch_id: uuid.UUID,
    *,
    base_payload: dict[str, Any],
    checked_main: dict[str, Any],
    branch_payload: dict[str, Any],
    origins_complete: bool,
) -> frozenset[BlobRef]:
    """Apply the branch onto main in place and return released photo blob refs.

    Updates matched rows in place so attached metrics, photos and alerts survive.
    Re-reads main after locking the variables it writes: scans ignore the merge's
    lock on main and can add rows or raise statuses after ``checked_main`` was read.
    """
    await _lock_written_variables(session, base_payload, checked_main, branch_payload)
    # Before any write: the twin each thread-holding branch row reads its
    # discussion through today, preferred over the row the merge lands it on.
    thread_twins = await _event_thread_twins(session, project_id=project_id, branch_id=branch_id)
    main_payload = await build_plan_snapshot(session, project_id, branch_id=main_branch_id)
    if not origins_complete:
        places = await row_places(session, project_id, branch_id)
        branch_payload = in_row_order(branch_payload, places)
    landing = plan_merge(
        base_payload, main_payload, branch_payload, origins_complete=origins_complete
    )
    await refuse_merge(session, project_id, branch_id, landing, main_payload, branch_payload)
    applier = _MergeApplier(
        session, project_id, main_branch_id, branch_payload, branch_id=branch_id, landing=landing
    )
    await apply_update_plan(
        session, project_id, main_branch_id, landing.ops, branch_payload, applier=applier
    )
    await _hand_over_event_discussions(
        session, thread_twins=thread_twins, landed=applier.landed, deleted=applier.deleted
    )
    return frozenset(applier.released_blobs)


def _touched_event_type_names(
    base_payload: dict[str, Any], branch_payload: dict[str, Any]
) -> set[str]:
    """Return event-type names added, removed, or with changed type-level metadata.

    Used for event-type owner approval gating. Child-only changes under an
    unchanged event type do not trigger owner gating.
    """
    base_by_name = {e["name"]: e for e in base_payload.get("event_types", [])}
    branch_by_name = {e["name"]: e for e in branch_payload.get("event_types", [])}
    touched: set[str] = set()
    for name in set(base_by_name) | set(branch_by_name):
        b = base_by_name.get(name)
        n = branch_by_name.get(name)
        if b is None or n is None or _entity_changed(b, n, CONFLICT_KEYS["event_type"]):
            touched.add(name)
    return touched


async def _owners_still_members(
    session: AsyncSession,
    project_id: uuid.UUID,
    owners_by_et: dict[uuid.UUID, set[uuid.UUID]],
) -> dict[uuid.UUID, set[uuid.UUID]]:
    """Filter event-type owners to users who still have editor access in the project.

    Prevents removed members or viewers from blocking merges or being assigned
    as reviewers. Types left with no eligible owner count as unowned.
    """
    all_owner_ids: set[uuid.UUID] = set()
    for ids in owners_by_et.values():
        all_owner_ids |= ids
    if not all_owner_ids:
        return {}
    members = await project_access.editors_among(session, project_id, all_owner_ids)
    kept = {et_id: ids & members for et_id, ids in owners_by_et.items()}
    return {et_id: ids for et_id, ids in kept.items() if ids}


async def _check_owner_approvals(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    main_branch_id: uuid.UUID,
    branch_id: uuid.UUID,
    base_payload: dict[str, Any],
    branch_payload: dict[str, Any],
    current_plan_hash: str,
) -> None:
    """Block the merge when an owned event type is touched without an owner's
    FRESH approval (stale approvals — content edited after review — don't
    count). Owners attach to live main rows only, so unowned event types
    (including freshly added ones that don't exist on main yet) auto-pass."""
    touched = _touched_event_type_names(base_payload, branch_payload)
    if not touched:
        return

    rows = await session.execute(
        select(EventType.id, EventType.name).where(
            EventType.project_id == project_id,
            EventType.branch_id == main_branch_id,
            EventType.name.in_(list(touched)),
        )
    )
    main_name_to_id = {name: et_id for et_id, name in rows.all()}
    if not main_name_to_id:
        return

    owners = await session.execute(
        select(EventTypeOwner.event_type_id, EventTypeOwner.user_id).where(
            EventTypeOwner.event_type_id.in_(list(main_name_to_id.values()))
        )
    )
    owners_by_et: dict[uuid.UUID, set[uuid.UUID]] = {}
    for et_id, user_id in owners.all():
        owners_by_et.setdefault(et_id, set()).add(user_id)
    owners_by_et = await _owners_still_members(session, project_id, owners_by_et)
    if not owners_by_et:
        return

    approver_ids, _stale = await _load_fresh_approver_ids(
        session, branch_id=branch_id, current_plan_hash=current_plan_hash
    )

    missing: list[dict[str, Any]] = []
    for name, et_id in main_name_to_id.items():
        owners_set = owners_by_et.get(et_id)
        if not owners_set:
            continue
        if not (owners_set & approver_ids):
            missing.append(
                {
                    "event_type": name,
                    "owner_user_ids": [str(u) for u in sorted(owners_set, key=str)],
                }
            )
    if missing:
        raise HTTPException(
            status_code=409,
            detail={"missing_owner_approvals": missing},
        )


async def _check_plan_policies(
    session: AsyncSession,
    *,
    project: Project,
    branch: PlanBranch,
    user_id: uuid.UUID,
    base_payload: dict[str, Any],
    branch_payload: dict[str, Any],
    current_plan_hash: str,
) -> None:
    """Raise 409 if any installed extension reports a blocking merge policy violation.

    Passes fresh approvals filtered to current project editors. No-op when no
    extensions are installed.
    """
    if not extensions.extensions():
        return
    fresh_ids, _stale = await _load_fresh_approver_ids(
        session, branch_id=branch.id, current_plan_hash=current_plan_hash
    )
    approver_ids = (
        await project_access.editors_among(session, project.id, fresh_ids) if fresh_ids else set()
    )
    violations = await extensions.plan_policy_violations(
        session,
        PlanPolicyContext(
            phase="merge",
            organization_id=project.organization_id,
            project_id=project.id,
            project_slug=project.slug,
            branch_id=branch.id,
            actor_id=user_id,
            base_snapshot=base_payload,
            branch_snapshot=branch_payload,
            author_id=branch.created_by,
            approver_ids=frozenset(approver_ids),
        ),
    )
    refused = blocking(violations)
    if refused:
        raise HTTPException(status_code=409, detail=refusal_detail(refused))


async def assign_owner_reviewers_for_branch(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch: PlanBranch,
) -> list[uuid.UUID]:
    """Upsert eligible owners of touched main event types as reviewers on ``branch``.

    Called on ``submit`` so required owner approvers appear up front. Excludes
    ``branch.created_by`` and users without editor access. Idempotent; does not
    commit.
    """
    main_branch_id = await ensure_main_branch_id(session, project_id)

    base_payload = await read_base(session, branch) or {}
    branch_payload = await build_plan_snapshot(session, project_id, branch_id=branch.id)

    touched = _touched_event_type_names(base_payload, branch_payload)
    if not touched:
        return []

    # Only live (main) rows can be owned — a type freshly added on the branch has
    # no owner yet, so it drops out here.
    rows = await session.execute(
        select(EventType.id).where(
            EventType.project_id == project_id,
            EventType.branch_id == main_branch_id,
            EventType.name.in_(list(touched)),
        )
    )
    main_et_ids = [et_id for (et_id,) in rows.all()]
    if not main_et_ids:
        return []

    owners_by_et = await _owners_still_members(
        session, project_id, await load_owner_user_ids(session, main_et_ids)
    )
    owner_ids: set[uuid.UUID] = set()
    for ids in owners_by_et.values():
        owner_ids |= ids
    if branch.created_by is not None:
        owner_ids.discard(branch.created_by)
    if not owner_ids:
        return []

    existing = await session.execute(
        select(PlanBranchReviewer.user_id).where(PlanBranchReviewer.branch_id == branch.id)
    )
    already = {user_id for (user_id,) in existing.all()}
    added: list[uuid.UUID] = []
    for user_id in sorted(owner_ids - already, key=str):
        session.add(PlanBranchReviewer(branch_id=branch.id, user_id=user_id))
        added.append(user_id)
    return added


def _snapshot_event_key(event: dict[str, Any]) -> tuple[str, str]:
    """An event's natural key in a plan snapshot: ``(event_type_name, name)``.

    The name alone is not a key — two event types may each have a ``login`` —
    and a dict keyed on it keeps whichever sorts last.
    """
    return (str(event.get("event_type_name") or ""), str(event["name"]))


def _touched_event_names(
    base_payload: dict[str, Any], branch_payload: dict[str, Any]
) -> set[tuple[str, str]]:
    """Return ``(event_type_name, name)`` keys added or with changed status or description.

    Moving an event to another type counts as added. Pure reorders and unchanged
    carry-overs are excluded.
    """
    base_by_key = {_snapshot_event_key(e): e for e in base_payload.get("events", [])}
    touched: set[tuple[str, str]] = set()
    for key, branch_event in {
        _snapshot_event_key(e): e for e in branch_payload.get("events", [])
    }.items():
        base_event = base_by_key.get(key)
        if base_event is None or any(
            base_event.get(field) != branch_event.get(field) for field in ("status", "description")
        ):
            touched.add(key)
    return touched


def scope_event_ids(
    base_payload: dict[str, Any],
    branch_payload: dict[str, Any],
    post_payload: dict[str, Any],
) -> list[str]:
    """Main-branch ids of the events a merge added or changed, in a stable order.

    The touched keys (see ``_touched_event_names``) resolved against the
    post-merge snapshot of main. An event the merge left out of main (it cannot
    be resolved) is skipped. ``[]`` means the merge touched no events.
    """
    touched = _touched_event_names(base_payload, branch_payload)
    post_id_by_key = {_snapshot_event_key(e): e["id"] for e in post_payload.get("events", [])}
    return [str(post_id_by_key[key]) for key in sorted(touched) if key in post_id_by_key]


async def _enqueue_implementation_ticket(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    branch_name: str,
    event_ids: list[str],
) -> None:
    """Best-effort enqueue of a tracker ticket for added or changed merged events.

    Runs after the merge commits; logs and swallows all errors so tracker
    failures never fail or roll back the merge.
    """
    try:
        if not event_ids:
            return
        config = await session.scalar(
            select(ProjectTrackerConfig).where(ProjectTrackerConfig.project_id == project_id)
        )
        if config is None or not config.enabled:
            return
        summary = f"Implement {len(event_ids)} event(s) from branch '{branch_name}'"
        await enqueue_now(
            CREATE_IMPLEMENTATION_TICKET,
            str(project_id),
            str(branch_id),
            event_ids,
            summary,
        )
    except Exception:  # tracker automation must never break a merge
        logger.exception("Failed to enqueue implementation ticket for branch %s", branch_id)


class _MergeOutcome(NamedTuple):
    # The post-merge snapshot of the live plan.
    post_payload: dict[str, Any]
    # Uploaded photos deleted from main by the merge, for ``_release_photo_blobs``.
    released_blobs: frozenset[BlobRef]
    # The merge revision recorded in the same commit.
    revision_id: uuid.UUID


async def _release_photo_blobs(
    session: AsyncSession, *, branch_id: uuid.UUID, blobs: frozenset[BlobRef]
) -> None:
    """Best-effort deletion of unreferenced photo blobs after the merge commits.

    Uses a dedicated session so a failure cannot abort the request session.
    Never raises or rolls back the committed merge.
    """
    if not blobs:
        return
    try:
        async with AsyncSession(session.bind, expire_on_commit=False) as blob_session:
            await delete_unreferenced_blobs(blob_session, blobs)
    except Exception:  # a leaked blob must never break a merge
        logger.exception("Failed to release photo blobs after merging branch %s", branch_id)


async def _commit_merged_plan(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    main_branch_id: uuid.UUID,
    branch: PlanBranch,
    user_id: uuid.UUID,
    plan: ThreeWay,
    sides: Sides,
) -> _MergeOutcome:
    """Apply the branch onto main, record the merge revision and commit.

    If both sides changed something, the chosen sides are first written onto the
    branch, main becomes its base and fresh approvals move to the new content hash.
    An ``IntegrityError`` or a retryable ``DBAPIError`` becomes a 409. The
    constraint's text goes only to the log: in the response it would leak the schema.
    """
    # Copy ORM attributes to locals before writing: a rollback on IntegrityError
    # expires every object in the identity map (expire_on_commit=False only
    # covers commits), so reading ``branch.id`` in the except block would trigger
    # lazy async IO and raise MissingGreenlet.
    branch_id = branch.id
    branch_name = branch.name
    origins_complete = branch.origin_ids_complete
    base_payload, branch_payload = sides.base or {}, sides.branch
    try:
        if plan.rows:
            _applied, rebased = await rebase_onto_main(
                session, branch, plan, sides, user_id=user_id
            )
            base_payload = rebased.payload
            branch_payload = await build_plan_snapshot(session, project_id, branch_id=branch_id)
            await session.execute(
                update(PlanBranchApproval)
                .where(
                    PlanBranchApproval.branch_id == branch_id,
                    PlanBranchApproval.plan_hash == plan_snapshot_hash(sides.branch),
                )
                .values(plan_hash=plan_snapshot_hash(branch_payload))
            )
        released_blobs = await _apply_merge(
            session,
            project_id,
            main_branch_id,
            branch_id,
            base_payload=base_payload,
            checked_main=sides.main,
            branch_payload=branch_payload,
            origins_complete=origins_complete,
        )
        # Post-merge snapshot of the live plan.
        post_payload = await build_plan_snapshot(session, project_id, branch_id=main_branch_id)
        revision_id = uuid.uuid4()
        session.add(
            PlanRevision(
                id=revision_id,
                project_id=project_id,
                created_by=user_id,
                summary=f"Merged branch '{branch_name}'",
                kind=PlanRevisionKind.merge.value,
                branch_id=branch_id,
                payload=post_payload,
            )
        )
        # Saved with the merge, whether or not a tracker ticket follows: the
        # release scorecard lists these events.
        branch.scope_event_ids = scope_event_ids(base_payload, branch_payload, post_payload)
        branch.status = BranchStatus.merged.value
        branch.merged_at = datetime.now(UTC)
        branch.merged_by = user_id
        await session.commit()
    except IntegrityError as exc:
        # Explicit, though ``get_session`` would also roll back on the way out:
        # this leaves the session usable and drops the ``FOR UPDATE`` lock on the
        # branch at the point of failure rather than at the edge of the request.
        await session.rollback()
        # ``branch_id``, never ``branch.id`` — see the note above the try.
        logger.exception("Merge of branch %s was rejected by a database constraint", branch_id)
        raise constraint_violation() from exc
    except DBAPIError as exc:
        await session.rollback()
        if not is_retryable(exc):
            raise
        raise HTTPException(
            status_code=409,
            detail={
                "merge_retry": True,
                "message": "A scan was writing main at the same time. Merge again.",
            },
        ) from exc
    return _MergeOutcome(
        post_payload=post_payload, released_blobs=released_blobs, revision_id=revision_id
    )


async def merge_branch(
    session: AsyncSession,
    slug: str,
    branch_id: uuid.UUID,
    user_id: uuid.UUID,
) -> PlanBranchDetailResponse:
    project = await _resolve_project(session, slug)
    branch = await lock_branch_for_update(session, project.id, branch_id)
    _reject_main(branch)
    if branch.status == BranchStatus.merged.value:
        raise HTTPException(status_code=400, detail="Branch is already merged")
    if branch.status != BranchStatus.approved.value:
        raise HTTPException(status_code=409, detail="Branch must be approved before merging")

    main_branch_id = await ensure_main_branch_id(session, project.id)
    # Lock main after the working branch (``plan_branch_locks`` lock order) and
    # before reading main for conflict checks, so concurrent main plan writes
    # commit before the check or wait until after the merge commits. No-op off
    # PostgreSQL.
    await lock_main_plan_for_merge(session, main_branch_id)
    sides = await read_sides(session, project.id, branch, main_branch_id)
    require_complete_base(sides.base)
    assert sides.base is not None
    base_payload, main_payload, branch_payload = sides.base, sides.main, sides.branch

    # The stored choices settle every overlap, provided main still holds the
    # value each was made against (``load_current_choices``); what no choice
    # settles is refused beside the rows still open.
    plan, _choices = await plan_with_choices(session, branch, sides)
    refusal = {
        "unresolved_field_conflicts": plan.unresolved,
        "conflicts": merge_refusals(plan),
    }
    if any(refusal.values()):
        raise HTTPException(
            status_code=409, detail={key: found for key, found in refusal.items() if found}
        )

    current_plan_hash = plan_snapshot_hash(branch_payload)
    await _check_min_approvals(
        session, project_id=project.id, branch=branch, current_plan_hash=current_plan_hash
    )

    await _check_owner_approvals(
        session,
        project_id=project.id,
        main_branch_id=main_branch_id,
        branch_id=branch.id,
        base_payload=base_payload,
        branch_payload=branch_payload,
        current_plan_hash=current_plan_hash,
    )

    await _check_plan_policies(
        session,
        project=project,
        branch=branch,
        user_id=user_id,
        base_payload=base_payload,
        branch_payload=branch_payload,
        current_plan_hash=current_plan_hash,
    )

    outcome = await _commit_merged_plan(
        session,
        project_id=project.id,
        main_branch_id=main_branch_id,
        branch=branch,
        user_id=user_id,
        plan=plan,
        sides=sides,
    )
    post_payload = outcome.post_payload
    await session.refresh(branch)

    # The blobs of photos the merge deleted from main that no row holds any
    # more. Best-effort; the merge is already committed.
    await _release_photo_blobs(session, branch_id=branch.id, blobs=outcome.released_blobs)

    # The merge rewrote main's event types and meta fields behind the service
    # functions that invalidate these caches on every other write, so main's
    # lists (and the project list's counts) would stay pre-merge until their
    # TTLs ran out. Best-effort by construction: delete_prefix swallows Redis
    # errors.
    for prefix in (
        cache.prefix_event_types(project.id),
        cache.prefix_meta_fields(project.id),
        cache.prefix_projects(),
    ):
        await cache.delete_prefix(prefix)

    # Post-merge tracker automation (best-effort; the merge is already committed).
    await _enqueue_implementation_ticket(
        session,
        project_id=project.id,
        branch_id=branch.id,
        branch_name=branch.name,
        event_ids=branch.scope_event_ids or [],
    )

    # Best-effort immediate search reindex in a separate session so a failure
    # cannot abort the request session or expire objects held by the caller
    # after the merge has already committed.
    try:
        async with AsyncSession(session.bind, expire_on_commit=False) as reindex_session:
            # The branch's own rows changed too where choices landed on it.
            for changed_id in (main_branch_id, *([branch.id] if plan.rows else [])):
                await search_service.reindex_project_branch(
                    reindex_session, project_id=project.id, branch_id=changed_id, slug=slug
                )
    except Exception:  # search staleness must never break a merge
        logger.exception("Failed to reindex search after merging branch %s", branch_id)
    await _announce_merge(
        session,
        slug=slug,
        project_id=project.id,
        branch_id=branch.id,
        branch_name=branch.name,
        author_id=branch.created_by,
        actor_id=user_id,
    )
    await _enqueue_plan_change_feed(
        session,
        project_id=project.id,
        revision_id=outcome.revision_id,
        branch_id=branch.id,
        branch_name=branch.name,
        author_id=branch.created_by,
        actor_id=user_id,
        before_payload=main_payload,
        after_payload=post_payload,
    )
    return await _to_detail(session, branch)


async def _enqueue_plan_change_feed(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    revision_id: uuid.UUID,
    branch_id: uuid.UUID,
    branch_name: str,
    author_id: uuid.UUID | None,
    actor_id: uuid.UUID,
    before_payload: dict[str, Any],
    after_payload: dict[str, Any],
) -> None:
    """Queue the merge's changelog for destinations that opted in to plan changes.

    Best-effort, like the notification above: the merge is committed, so a
    failure here is logged and never fails the merge. The service opens its own
    session on the request's bind.
    """
    try:
        await plan_change_feed_service.enqueue_merge_changelog(
            session.bind,
            project_id=project_id,
            revision_id=revision_id,
            branch_id=branch_id,
            branch_name=branch_name,
            author_id=author_id,
            actor_id=actor_id,
            before_payload=before_payload,
            after_payload=after_payload,
        )
    except Exception:  # a feed message must never break a merge
        logger.exception("Failed to queue the plan change feed for branch %s", branch_id)


async def _announce_merge(
    session: AsyncSession,
    *,
    slug: str,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    branch_name: str,
    author_id: uuid.UUID | None,
    actor_id: uuid.UUID,
) -> None:
    """Best-effort ``branch_merged`` notification to author, reviewers and watchers.

    Runs in a separate session so failures cannot abort the request session or
    affect the committed merge. ``notify`` filters out the actor, non-members
    and muted users.
    """
    try:
        async with AsyncSession(session.bind, expire_on_commit=False) as notify_session:
            reviewers = set(
                (
                    await notify_session.scalars(
                        select(PlanBranchReviewer.user_id).where(
                            PlanBranchReviewer.branch_id == branch_id
                        )
                    )
                ).all()
            )
            actor = await notify_session.get(User, actor_id)
            who = (actor.name or actor.email) if actor is not None else "Someone"
            await notification_service.notify(
                notify_session,
                project_id=project_id,
                kind="branch_merged",
                entity_type=subscription_service.BRANCH,
                entity_id=branch_id,
                title=f"{who} merged branch {branch_name} into main",
                url=await project_link(notify_session, project_id, f"/branches/{branch_id}"),
                actor_user_id=actor_id,
                user_ids={*reviewers, *([author_id] if author_id is not None else [])},
                watchers_of=[(subscription_service.BRANCH, branch_id)],
            )
            await notify_session.commit()
    except Exception:  # a notification must never break a merge
        logger.exception("Failed to notify about merged branch %s", branch_id)
