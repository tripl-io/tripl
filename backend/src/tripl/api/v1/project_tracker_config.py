from fastapi import APIRouter

from tripl.api.audit import AuditDep
from tripl.api.deps import OwnerUserDep, SessionDep
from tripl.schemas.project_tracker_config import (
    ProjectTrackerConfigResponse,
    ProjectTrackerConfigUpdate,
)
from tripl.services.projects import project_tracker_config_service

router = APIRouter(
    prefix="/projects/{slug}/tracker-config",
    tags=["tracker-config"],
)


@router.get("", response_model=ProjectTrackerConfigResponse)
async def get_project_tracker_config(
    session: SessionDep, slug: str
) -> ProjectTrackerConfigResponse:
    return await project_tracker_config_service.get_project_tracker_config(session, slug)


@router.patch("", response_model=ProjectTrackerConfigResponse)
async def update_project_tracker_config(
    session: SessionDep,
    _current_user: OwnerUserDep,
    audit: AuditDep,
    slug: str,
    data: ProjectTrackerConfigUpdate,
) -> ProjectTrackerConfigResponse:
    """Update the project's issue-tracker settings (org owner or admin, browser session).

    Editors cannot change them, because they hold an API token and decide where
    tickets are filed.
    """
    config = await project_tracker_config_service.update_project_tracker_config(
        session,
        slug,
        data,
    )
    # NEVER audit the raw token — drop it from the recorded payload.
    audit_payload = data.model_dump(exclude_unset=True, exclude_none=True)
    audit_payload.pop("api_token", None)
    await audit(
        "project_tracker_config.update",
        target_id=config.id,
        target_name=slug,
        payload=audit_payload,
    )
    return config
