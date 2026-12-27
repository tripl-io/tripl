from fastapi import APIRouter

from tripl.api.audit import AuditDep
from tripl.api.deps import OwnerUserDep, SessionDep
from tripl.models.project_branch_settings import ProjectBranchSettings
from tripl.schemas.project_branch_settings import (
    ProjectBranchSettingsResponse,
    ProjectBranchSettingsUpdate,
)
from tripl.services.projects import project_branch_settings_service

router = APIRouter(
    prefix="/projects/{slug}/branch-settings",
    tags=["branch-settings"],
)


@router.get("", response_model=ProjectBranchSettingsResponse)
async def get_project_branch_settings(
    session: SessionDep, slug: str
) -> ProjectBranchSettingsResponse:
    return await project_branch_settings_service.get_project_branch_settings(session, slug)


@router.patch("", response_model=ProjectBranchSettingsResponse)
async def update_project_branch_settings(
    session: SessionDep,
    _current_user: OwnerUserDep,
    audit: AuditDep,
    slug: str,
    data: ProjectBranchSettingsUpdate,
) -> ProjectBranchSettings:
    """Update the branch review policy (org owner or admin, browser session).

    Editors cannot change it, because it limits what they may merge. It covers
    merges only: it does not stop an editor from editing ``main`` directly or
    managing event-type owners.
    """
    settings = await project_branch_settings_service.update_project_branch_settings(
        session,
        slug,
        data,
    )
    await audit(
        "plan_branch_settings.update",
        target_type="project_branch_settings",
        target_id=settings.id,
        target_name=slug,
        payload=data.model_dump(exclude_unset=True, exclude_none=True),
    )
    return settings
