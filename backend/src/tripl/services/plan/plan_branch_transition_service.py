"""The branch review workflow: submit, request changes, approve, reopen, close."""

from __future__ import annotations

import uuid

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.plan_branch import BranchStatus, PlanBranch
from tripl.models.plan_branch_approval import PlanBranchApproval
from tripl.models.plan_branch_merge_resolution import PlanBranchMergeResolution
from tripl.models.plan_branch_reviewer import PlanBranchReviewer
from tripl.schemas.plan_branch import BranchTransitionAction, PlanBranchDetailResponse
from tripl.services.notifications import (
    notification_announce,
    notification_service,
    subscription_service,
)
from tripl.services.plan.plan_branch_locks import lock_branch_for_update
from tripl.services.plan.plan_branch_merge_service import assign_owner_reviewers_for_branch
from tripl.services.plan.plan_branch_service import (
    _branch_url,
    _reject_main,
    _resolve_project_id,
    _to_detail,
)
from tripl.services.plan.plan_revision_service import build_plan_snapshot, plan_snapshot_hash
from tripl.services.projects.project_branch_settings_service import read_branch_merge_policy

# action -> (allowed source states, target state)
_TRANSITIONS: dict[str, tuple[set[str], str]] = {
    "submit": (
        {BranchStatus.draft.value, BranchStatus.changes_requested.value},
        BranchStatus.ready_for_review.value,
    ),
    "request_changes": (
        {BranchStatus.ready_for_review.value, BranchStatus.approved.value},
        BranchStatus.changes_requested.value,
    ),
    # approve is also legal from "approved" so further reviewers can stack
    # approvals toward the project's min_approvals quota — the first approve
    # flips the status, later ones only add PlanBranchApproval rows.
    "approve": (
        {BranchStatus.ready_for_review.value, BranchStatus.approved.value},
        BranchStatus.approved.value,
    ),
    "reopen": (
        {
            BranchStatus.approved.value,
            BranchStatus.changes_requested.value,
            BranchStatus.closed.value,
        },
        BranchStatus.draft.value,
    ),
    "close": (
        {
            BranchStatus.draft.value,
            BranchStatus.ready_for_review.value,
            BranchStatus.changes_requested.value,
            BranchStatus.approved.value,
        },
        BranchStatus.closed.value,
    ),
}
# Transitions that invalidate prior approvals (fresh review needed).
_APPROVAL_CLEARING_ACTIONS = {"submit", "request_changes", "reopen"}


async def transition_branch(
    session: AsyncSession,
    slug: str,
    branch_id: uuid.UUID,
    action: BranchTransitionAction,
    user_id: uuid.UUID,
) -> PlanBranchDetailResponse:
    project_id = await _resolve_project_id(session, slug)
    branch = await lock_branch_for_update(session, project_id, branch_id)
    _reject_main(branch)
    if branch.status == BranchStatus.merged.value:
        raise HTTPException(status_code=400, detail="Merged branches are immutable")

    allowed_from, target = _TRANSITIONS[action]
    if branch.status not in allowed_from:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot {action} from status '{branch.status}'",
        )

    if action == "approve":
        policy = await read_branch_merge_policy(session, project_id)
        if policy.block_self_approval and branch.created_by == user_id:
            raise HTTPException(
                status_code=403,
                detail="Branch authors cannot approve their own branch",
            )

    branch.status = target

    if action in _APPROVAL_CLEARING_ACTIONS:
        await session.execute(
            delete(PlanBranchApproval).where(PlanBranchApproval.branch_id == branch.id)
        )
        # Same lifecycle as approvals: once the branch goes back into draft /
        # changes-requested / ready-for-review, prior per-field merge choices
        # don't survive — the reviewer makes a fresh round of picks against
        # the new base/ours/theirs.
        await session.execute(
            delete(PlanBranchMergeResolution).where(
                PlanBranchMergeResolution.branch_id == branch.id
            )
        )

    if action == "approve":
        # Pin the approval to the content being approved: the merge gates only
        # count approvals whose hash still matches the branch.
        current_hash = plan_snapshot_hash(
            await build_plan_snapshot(session, project_id, branch_id=branch.id)
        )
        # Upsert: re-approving by the same user restamps the content hash.
        existing = await session.scalar(
            select(PlanBranchApproval).where(
                PlanBranchApproval.branch_id == branch.id,
                PlanBranchApproval.user_id == user_id,
            )
        )
        if existing is None:
            session.add(
                PlanBranchApproval(branch_id=branch.id, user_id=user_id, plan_hash=current_hash)
            )
        else:
            existing.plan_hash = current_hash

    if action == "submit":
        # Surface the owners of touched event types as expected reviewers up
        # front — the same set the merge gate will later require an approval from.
        await assign_owner_reviewers_for_branch(session, project_id=project_id, branch=branch)

    # Best-effort in a savepoint: a failed notification never fails the step.
    await notification_announce.best_effort(
        session,
        f"branch {action}",
        lambda: _announce_transition(session, slug, branch, action=action, actor_id=user_id),
    )
    await session.commit()
    await session.refresh(branch)
    return await _to_detail(session, branch)


async def _reviewer_ids(session: AsyncSession, branch_id: uuid.UUID) -> set[uuid.UUID]:
    rows = await session.scalars(
        select(PlanBranchReviewer.user_id).where(PlanBranchReviewer.branch_id == branch_id)
    )
    return set(rows.all())


async def _announce_transition(
    session: AsyncSession,
    slug: str,
    branch: PlanBranch,
    *,
    action: str,
    actor_id: uuid.UUID,
) -> None:
    """Review steps that reach people (#259): submit asks the reviewers; approve
    tells the author, the reviewers and everyone watching the branch — the same
    audience as ``branch_merged``. Other steps are quiet."""
    if action not in ("submit", "approve"):
        return
    who = await notification_announce.actor_label(session, actor_id)
    if action == "submit":
        reviewers = await _reviewer_ids(session, branch.id)
        for reviewer_id in reviewers:
            await subscription_service.subscribe(
                session,
                user_id=reviewer_id,
                project_id=branch.project_id,
                entity_type=subscription_service.BRANCH,
                entity_id=branch.id,
                reason="reviewer",
            )
        await notification_service.notify(
            session,
            project_id=branch.project_id,
            kind="branch_review_requested",
            entity_type=subscription_service.BRANCH,
            entity_id=branch.id,
            title=f"{who} asked for your review of branch {branch.name}",
            url=await _branch_url(session, branch),
            actor_user_id=actor_id,
            user_ids=reviewers,
        )
        return
    await notification_service.notify(
        session,
        project_id=branch.project_id,
        kind="branch_approved",
        entity_type=subscription_service.BRANCH,
        entity_id=branch.id,
        title=f"{who} approved branch {branch.name}",
        url=await _branch_url(session, branch),
        actor_user_id=actor_id,
        user_ids={
            *(await _reviewer_ids(session, branch.id)),
            *([branch.created_by] if branch.created_by is not None else []),
        },
        watchers_of=[(subscription_service.BRANCH, branch.id)],
    )
