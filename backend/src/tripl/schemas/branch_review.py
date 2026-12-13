"""The caller's "waiting on you" queue of plan-branch reviews."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from tripl.schemas.notification import NotificationActor

# The two states a review can wait in: asked for, or already approved by someone else.
QueuedBranchStatus = Literal["ready_for_review", "approved"]

MAX_BRANCH_REVIEWS_PAGE = 200


class BranchReviewQueueItem(BaseModel):
    project_id: uuid.UUID
    project_slug: str
    project_name: str
    branch_id: uuid.UUID
    branch_name: str
    status: QueuedBranchStatus
    author: NotificationActor | None
    # When the review was last asked of the caller (a submit, or being added as
    # a reviewer while the branch was in review); reminders do not move it.
    requested_at: datetime
    waiting_seconds: int
    # Whether the caller's role in the project may approve (viewers may not).
    can_approve: bool


class BranchReviewQueue(BaseModel):
    items: list[BranchReviewQueueItem]
    # Before the limit.
    total: int
