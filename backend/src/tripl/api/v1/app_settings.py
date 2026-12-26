from __future__ import annotations

from fastapi import APIRouter, Request

from tripl.api.deps import (
    CurrentUserDep,
    SessionDep,
    SettingsAdminUserDep,
    legacy_settings_org_id,
)
from tripl.schemas.app_settings import AiPromptDefaultsResponse, RowLimitDefaultsResponse
from tripl.schemas.event_photo import PhotoLimitsResponse
from tripl.services.orgs import photo_storage_service
from tripl.services.settings import app_settings_fields, app_settings_service

# Three reads the web app needs outside the settings pages. ``/settings`` binds no
# organization; the two limits resolve one (``deps.legacy_settings_org_id``): the
# default organization when self-hosted, the user's only organization when hosted.
# Everything else is under ``/orgs/{org}/settings`` and ``/platform/settings``.
router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("/photo-limits", response_model=PhotoLimitsResponse)
async def get_photo_limits(
    request: Request, session: SessionDep, current_user: CurrentUserDep
) -> PhotoLimitsResponse:
    """The photo upload limits, readable by every signed-in user.

    It is an editor's upload they refuse, and the browser should say so before
    the upload rather than after. The caller's organization's limits; the
    operator's when it resolves none. ``/orgs/{org}/settings/photo-limits`` names one.
    """
    org_id = await legacy_settings_org_id(request, session, current_user)
    policy = await photo_storage_service.policy_for_org(session, org_id)
    return photo_limits_response(policy)


def photo_limits_response(policy: photo_storage_service.PhotoPolicy) -> PhotoLimitsResponse:
    return PhotoLimitsResponse(
        photo_max_size_mb=policy.max_size_mb, photo_allowed_mime=list(policy.allowed_mime)
    )


@router.get("/row-limits", response_model=RowLimitDefaultsResponse)
async def get_row_limit_defaults(
    request: Request, session: SessionDep, current_user: CurrentUserDep
) -> RowLimitDefaultsResponse:
    """The instance row caps a scan falls back to, readable by every signed-in user.

    Admin-only would hide the real numbers from the editors who fill in a scan's
    Limits. Two integers, nothing about the connection.

    The caller's organization's caps; ``/orgs/{org}/settings/row-limits`` names one explicitly.
    """
    org_id = await legacy_settings_org_id(request, session, current_user)
    config = await app_settings_service.get_row_limit_defaults(session, org_id=org_id)
    return RowLimitDefaultsResponse(
        scan_row_limit_default=config.scan_row_limit_default,
        metrics_row_limit_default=config.metrics_row_limit_default,
    )


@router.get("/ai/defaults", response_model=AiPromptDefaultsResponse)
async def get_ai_prompt_defaults(_current_user: SettingsAdminUserDep) -> AiPromptDefaultsResponse:
    """The built-in AI system prompts, for each prompt's "Restore default"."""
    return AiPromptDefaultsResponse(**app_settings_fields.PROMPT_DEFAULTS)
