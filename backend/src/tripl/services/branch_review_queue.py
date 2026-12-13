"""The "waiting on you" queue of plan-branch reviews, and who is due a reminder.

A review is open for a user when they are an explicit reviewer
(``plan_branch_reviewers``) of a working branch that is ``ready_for_review`` or
``approved``, they did not author it, and they have not approved it in this
round (approvals are wiped on submit, request changes and reopen). Nothing
stores when the review was asked, so ``requested_at`` is the later of the
reviewer row's ``created_at`` and the newest ``branch_review_requested``
notification that is not a reminder (every submit writes a fresh one per
reviewer, and so does adding a reviewer while the branch is in review).

Reminders reuse that notification kind and tell themselves apart by a
``review_reminder`` query parameter on their URL.

The one candidate statement serves the API (one user, async) and the reminder
worker (all users, sync); neither runs a query per project or per branch.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import Row, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select

from tripl.middleware.org_context import require_org_id
from tripl.models.notification import Notification, NotificationKind
from tripl.models.plan_branch import BranchKind, BranchStatus, PlanBranch
from tripl.models.plan_branch_approval import PlanBranchApproval
from tripl.models.plan_branch_reviewer import PlanBranchReviewer
from tripl.models.project import Project
from tripl.models.user import User
from tripl.schemas.branch_review import BranchReviewQueue, BranchReviewQueueItem
from tripl.schemas.notification import NotificationActor
from tripl.services.project_access import can_edit, member_project_ids, member_roles
from tripl.services.subscription_service import BRANCH

# The URL query parameter that marks a notification as a reminder.
REVIEW_REMINDER_URL_PARAM = "review_reminder"

# A review waits this long before the first reminder, and a reminder repeats at
# most this often (the notification throttle window).
REVIEW_REMINDER_AFTER = timedelta(days=3)
REVIEW_REMINDER_EVERY = timedelta(days=3)

_OPEN_STATUSES = (BranchStatus.ready_for_review.value, BranchStatus.approved.value)


def _candidates_stmt(
    *, user_id: uuid.UUID | None, project_ids: Iterable[uuid.UUID] | None
) -> Select[Any]:
    """Open (reviewer, branch) pairs, one row each, with the project and author."""
    author = User.__table__.alias("author")
    stmt = (
        select(
            PlanBranchReviewer.user_id,
            PlanBranchReviewer.created_at.label("reviewer_since"),
            PlanBranch.id.label("branch_id"),
            PlanBranch.name.label("branch_name"),
            PlanBranch.status,
            PlanBranch.project_id,
            Project.name.label("project_name"),
            Project.slug.label("project_slug"),
            Project.is_demo,
            author.c.id.label("author_id"),
            author.c.name.label("author_name"),
            author.c.email.label("author_email"),
        )
        .join(PlanBranch, PlanBranch.id == PlanBranchReviewer.branch_id)
        .join(Project, Project.id == PlanBranch.project_id)
        .outerjoin(author, author.c.id == PlanBranch.created_by)
        .where(
            PlanBranch.kind == BranchKind.working.value,
            PlanBranch.status.in_(_OPEN_STATUSES),
            or_(
                PlanBranch.created_by.is_(None),
                PlanBranch.created_by != PlanBranchReviewer.user_id,
            ),
            ~select(PlanBranchApproval.id)
            .where(
                PlanBranchApproval.branch_id == PlanBranch.id,
                PlanBranchApproval.user_id == PlanBranchReviewer.user_id,
            )
            .exists(),
        )
    )
    if user_id is not None:
        stmt = stmt.where(PlanBranchReviewer.user_id == user_id)
    if project_ids is not None:
        stmt = stmt.where(PlanBranch.project_id.in_(set(project_ids)))
    return stmt


def _last_request_stmt(
    *, user_id: uuid.UUID | None, branch_ids: Iterable[uuid.UUID]
) -> Select[Any]:
    """Newest real review request (not a reminder) per (user, branch)."""
    stmt = (
        select(
            Notification.user_id,
            Notification.entity_id,
            func.max(Notification.created_at),
        )
        .where(
            Notification.kind == NotificationKind.branch_review_requested.value,
            Notification.entity_type == BRANCH,
            Notification.entity_id.in_(set(branch_ids)),
            ~Notification.url.like(f"%{REVIEW_REMINDER_URL_PARAM}=%"),
        )
        .group_by(Notification.user_id, Notification.entity_id)
    )
    return cast(
        "Select[Any]", stmt if user_id is None else stmt.where(Notification.user_id == user_id)
    )


def requested_at_of(
    reviewer_since: datetime,
    last_request: datetime | None,
) -> datetime:
    """The later of the reviewer row's age and the last real request, in UTC."""
    since = _utc(reviewer_since)
    return since if last_request is None else max(since, _utc(last_request))


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def list_waiting_on(
    session: AsyncSession,
    user: User,
    *,
    limit: int,
    now: datetime | None = None,
) -> BranchReviewQueue:
    """Open reviews asked of ``user`` in the bound organization, oldest first."""
    moment = now or datetime.now(UTC)
    project_ids = await member_project_ids(session, user, require_org_id())
    if not project_ids:
        return BranchReviewQueue(items=[], total=0)
    candidates = (
        await session.execute(_candidates_stmt(user_id=user.id, project_ids=project_ids))
    ).all()
    if not candidates:
        return BranchReviewQueue(items=[], total=0)
    last = {
        entity_id: created
        for _user_id, entity_id, created in (
            await session.execute(
                _last_request_stmt(user_id=user.id, branch_ids=[c.branch_id for c in candidates])
            )
        ).all()
    }
    roles = await member_roles(session, user, {c.project_id for c in candidates})
    items = [
        BranchReviewQueueItem(
            project_id=row.project_id,
            project_slug=row.project_slug,
            project_name=row.project_name,
            branch_id=row.branch_id,
            branch_name=row.branch_name,
            status=row.status,
            author=(
                NotificationActor(id=row.author_id, name=row.author_name, email=row.author_email)
                if row.author_id is not None
                else None
            ),
            requested_at=requested,
            waiting_seconds=max(0, int((moment - requested).total_seconds())),
            can_approve=can_edit(roles.get(row.project_id)),
        )
        for row, requested in (
            (row, requested_at_of(row.reviewer_since, last.get(row.branch_id)))
            for row in candidates
        )
    ]
    items.sort(key=lambda item: (item.requested_at, str(item.branch_id)))
    return BranchReviewQueue(items=items[:limit], total=len(items))


def due_reviews(session: Session, now: datetime) -> list[tuple[Row[Any], datetime]]:
    """Open (reviewer, branch) rows whose request is at least the reminder age old.

    Demo projects are skipped. One candidate query and one grouped notification
    query, however many branches there are.
    """
    cutoff = now - REVIEW_REMINDER_AFTER
    rows = session.execute(
        _candidates_stmt(user_id=None, project_ids=None).where(
            Project.is_demo.is_(False),
            PlanBranchReviewer.created_at <= cutoff,
        )
    ).all()
    if not rows:
        return []
    last = {
        (user_id, entity_id): created
        for user_id, entity_id, created in session.execute(
            _last_request_stmt(user_id=None, branch_ids={row.branch_id for row in rows})
        ).all()
    }
    due: list[tuple[Row[Any], datetime]] = []
    for row in rows:
        requested = requested_at_of(row.reviewer_since, last.get((row.user_id, row.branch_id)))
        if requested <= cutoff:
            due.append((row, requested))
    return due


__all__ = [
    "REVIEW_REMINDER_AFTER",
    "REVIEW_REMINDER_EVERY",
    "REVIEW_REMINDER_URL_PARAM",
    "due_reviews",
    "list_waiting_on",
]
