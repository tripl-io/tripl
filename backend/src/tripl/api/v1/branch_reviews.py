"""``GET /me/branch-reviews``: the plan-branch reviews waiting on the caller.

The caller's own queue across the projects they belong to in the bound
organization. It carries no ``slug``, so a project-bound API key is refused by
the project-scope gate, like every other ``/me`` route.
"""

from typing import Annotated

from fastapi import APIRouter, Query

from tripl.api.deps import CurrentUserDep, SessionDep
from tripl.schemas.branch_review import MAX_BRANCH_REVIEWS_PAGE, BranchReviewQueue
from tripl.services.plan import branch_review_queue

router = APIRouter(tags=["plan-branches"])


@router.get("/me/branch-reviews", response_model=BranchReviewQueue)
async def list_my_branch_reviews(
    session: SessionDep,
    user: CurrentUserDep,
    limit: Annotated[int, Query(ge=1, le=MAX_BRANCH_REVIEWS_PAGE)] = 50,
) -> BranchReviewQueue:
    """Open branch reviews asked of the caller, oldest request first."""
    return await branch_review_queue.list_waiting_on(session, user, limit=limit)
