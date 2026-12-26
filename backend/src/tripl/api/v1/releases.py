import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from tripl.api.deps import SessionDep
from tripl.schemas.release import ReleaseList, ReleaseScorecardResponse, ScorecardFormat
from tripl.schemas.text_filters import FreeTextFilter
from tripl.services.metrics import release_scorecard_service
from tripl.services.projects.project_lookup import resolve_project_id

# Read-only: any project member may read. The target version is written on the
# branch (``PUT /branches/{id}/target-version``), not here.
router = APIRouter(prefix="/projects/{slug}/releases", tags=["releases"])


@router.get("", response_model=ReleaseList)
async def list_releases(session: SessionDep, slug: str) -> ReleaseList:
    """Target versions declared on open branches, newest first, with release status."""
    project_id = await resolve_project_id(session, slug)
    return await release_scorecard_service.list_releases(session, project_id)


@router.get("/scorecard", response_model=ReleaseScorecardResponse)
async def get_release_scorecard(
    session: SessionDep,
    slug: str,
    version: Annotated[FreeTextFilter | None, Query(max_length=500)] = None,
    branch_id: uuid.UUID | None = None,
    format: ScorecardFormat = "json",  # the public query parameter name
) -> ReleaseScorecardResponse:
    """What a release shipped: status per scan and a verdict per merged event.

    The version is a query parameter, not a path segment, because versions carry
    ``+`` and ``/``. With ``branch_id`` the version may be omitted (the branch's
    own target is used). ``format=markdown`` also fills ``markdown`` with release notes.
    """
    project_id = await resolve_project_id(session, slug)
    return await release_scorecard_service.build_scorecard(
        session,
        project_id,
        version=version,
        branch_id=branch_id,
        markdown=format == "markdown",
    )
