"""Uploaded ``tripl check`` runs (``tripl check --upload``) and code-usage routes.

``POST /projects/{slug}/check-runs`` uses ``get_check_upload_user`` (editor
browser session, ``write`` key, or project-bound ``check_upload`` key, which
needs only viewer project membership; ``read`` keys are refused). Read routes
expose run history, directory filters, and per-event code usage to project
members. ``/check-run-settings`` stores the project's source-link template
(editor-only).
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from tripl.api.audit import AuditDep
from tripl.api.deps import CheckUploadUserDep, EditorUserDep, SessionDep
from tripl.schemas.check_run import (
    CheckRootFilter,
    CheckRunCreate,
    CheckRunDirectoryListResponse,
    CheckRunListResponse,
    CheckRunResponse,
    CheckRunSettings,
    CheckRunSettingsUpdate,
    EventCodeUsageResponse,
)
from tripl.schemas.pagination import Offset
from tripl.schemas.text_filters import FreeTextFilter
from tripl.services.plan import check_run_service
from tripl.services.projects.project_lookup import resolve_project_id

router = APIRouter(prefix="/projects/{slug}", tags=["check-runs"])


@router.post("/check-runs", response_model=CheckRunResponse, status_code=201)
async def upload_check_run(
    session: SessionDep, slug: str, data: CheckRunCreate, user: CheckUploadUserDep
) -> CheckRunResponse:
    """Record a ``tripl check`` run for a repository directory (up to 5000 calls).

    Requires editor access or a project-bound ``check_upload`` API key. A run whose ``ref``
    is its ``default_branch`` replaces the calls shown as "used in code" for its repository
    and ``check_root``, unless it is older than the current run. Age is compared by
    ``pipeline_created_at`` when both runs have it, else by ``committed_at``. If neither can
    be compared, the later upload wins. Older runs, merge request runs and runs of other
    branches are kept as summaries only.
    """
    project_id = await resolve_project_id(session, slug)
    run = await check_run_service.record_run(session, project_id, data, user_id=user.id)
    return check_run_service.run_response(run)


@router.get("/check-runs", response_model=CheckRunListResponse)
async def list_check_runs(
    session: SessionDep,
    slug: str,
    # FreeTextFilter: bound into an equality, and a NUL aborts inside asyncpg
    # before SQL runs, so it is stripped first.
    repository: Annotated[
        FreeTextFilter | None,
        Query(max_length=255, description="Only the runs of this repository."),
    ] = None,
    check_root: Annotated[
        CheckRootFilter | None,
        Query(
            max_length=1000,
            description="Only the runs of this check directory (`.` for the repository root).",
        ),
    ] = None,
    default_branch: Annotated[
        bool, Query(description="Only the runs on their repository's default branch.")
    ] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Offset = 0,
) -> CheckRunListResponse:
    """The project's uploaded runs, newest first, each as a summary."""
    project_id = await resolve_project_id(session, slug)
    return await check_run_service.list_runs(
        session,
        project_id,
        repository=repository,
        check_root=check_root,
        default_branch_only=default_branch,
        limit=limit,
        offset=offset,
    )


@router.get("/check-runs/directories", response_model=CheckRunDirectoryListResponse)
async def list_check_run_directories(
    session: SessionDep, slug: str
) -> CheckRunDirectoryListResponse:
    """Every repository and check directory with a run still kept, with its run count.

    What the history's repository and check directory filters offer.
    """
    project_id = await resolve_project_id(session, slug)
    return await check_run_service.list_directories(session, project_id)


@router.get("/events/{event_id}/code-usage", response_model=EventCodeUsageResponse)
async def get_event_code_usage(
    session: SessionDep, slug: str, event_id: uuid.UUID
) -> EventCodeUsageResponse:
    """Where the code sends this event: the calls in each repository directory's current run.

    A directory whose current run has no call of the event is listed with no
    calls; one that never uploaded a default-branch run is not listed.
    ``code_url_template`` is the project's link template, null when unset.
    """
    project_id = await resolve_project_id(session, slug)
    return await check_run_service.event_code_usage(session, project_id, event_id)


@router.get("/check-run-settings", response_model=CheckRunSettings)
async def get_check_run_settings(session: SessionDep, slug: str) -> CheckRunSettings:
    """How the project links a place a check run found to its file."""
    project_id = await resolve_project_id(session, slug)
    return await check_run_service.get_settings(session, project_id)


@router.patch("/check-run-settings", response_model=CheckRunSettings)
async def update_check_run_settings(
    session: SessionDep,
    slug: str,
    data: CheckRunSettingsUpdate,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> CheckRunSettings:
    """Set or clear the link template; an editor's change (``settings.manage``).

    Not under ``/check-runs``: a ``check_upload`` key, which a viewer may hold,
    may write there, and this is a project setting.
    """
    project_id = await resolve_project_id(session, slug)
    settings = await check_run_service.update_settings(session, project_id, data)
    await audit(
        "check_run_settings.update",
        target_id=project_id,
        target_name=slug,
        payload=data.model_dump(exclude_unset=True),
    )
    return settings
