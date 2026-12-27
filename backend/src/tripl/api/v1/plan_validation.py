"""Plan validation route for ``tripl check``.

Read-only (viewers and ``read``-scope API keys allowed; non-members get 404).
Uses POST only to accept batch payloads (listed in
``tests/test_rbac.READ_LIKE_MUTATING_PATHS``). Supports ``?branch=`` (including
merged/closed), ``?revision=``, and ``?merge_with_main=true`` without writing
or taking locks.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from tripl.api.deps import BranchIdDep, MergeWithMainDep, SessionDep
from tripl.schemas.plan_validation import PlanValidationRequest, PlanValidationResponse
from tripl.services.plan import plan_validation_service
from tripl.services.projects.project_lookup import resolve_project_id

router = APIRouter(prefix="/projects/{slug}", tags=["plan-validation"])


@router.post("/plan/validate", response_model=PlanValidationResponse)
async def validate_plan(
    session: SessionDep,
    slug: str,
    data: PlanValidationRequest,
    branch_id: BranchIdDep,
    revision: Annotated[
        uuid.UUID | None,
        Query(
            description=(
                "Validate against this stored plan revision (`GET /revisions`) "
                "instead of the live plan. Not with `branch`."
            )
        ),
    ] = None,
    merge_with_main: MergeWithMainDep = False,
) -> PlanValidationResponse:
    """Validate up to 5000 tracking calls against the plan, a branch, or a revision.

    Read-only; ``null`` field values represent runtime values and are not errors.
    Returns 400 if ``revision`` is combined with ``branch`` or
    ``merge_with_main``.
    """
    if revision is not None and branch_id is not None:
        raise HTTPException(
            status_code=400,
            detail="Pass revision or branch, not both: a revision is already one fixed plan.",
        )
    if revision is not None and merge_with_main:
        raise HTTPException(
            status_code=400,
            detail="Pass revision or merge_with_main, not both: a revision is one fixed plan.",
        )
    project_id = await resolve_project_id(session, slug)
    return await plan_validation_service.validate_plan(
        session,
        project_id=project_id,
        branch_id=branch_id,
        data=data,
        revision_id=revision,
        merge_with_main=merge_with_main,
    )
