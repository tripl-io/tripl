"""Operator platform settings under ``/api/v1/platform/settings``.

Platform admins only, from a browser session; no organization is bound. The
platform-admin flag gives no access to an organization, and an organization role
gives none here. Holds the instance's own settings, the ``system`` status and the
defaults that organizations inherit. Account mail (sign-up, password reset,
invitations) always uses the relay set here.

Operator embedding changes propagate to inheriting organizations via the paced
stale-search sweep rather than an immediate global reindex.
"""

from __future__ import annotations

from fastapi import APIRouter

from tripl.api.audit import AuditDep
from tripl.api.deps import PlatformAdminUserDep, SessionDep
from tripl.schemas.app_settings import (
    AiSettingsTestRequest,
    EmailSettingsTestRequest,
    ServiceSettingsResponse,
    ServiceSettingsUpdate,
    SettingsTestResponse,
    TelemetryStatusResponse,
)
from tripl.services.orgs import org_settings_service
from tripl.services.settings import (
    app_settings_payload,
    app_settings_service,
    settings_probe,
    telemetry_service,
)

router = APIRouter(prefix="/platform/settings", tags=["platform"])


@router.get("", response_model=ServiceSettingsResponse)
async def get_platform_settings(
    session: SessionDep,
    _current_user: PlatformAdminUserDep,
) -> ServiceSettingsResponse:
    return ServiceSettingsResponse.model_validate(
        await app_settings_service.get_service_settings(session)
    )


@router.patch("", response_model=ServiceSettingsResponse)
async def patch_platform_settings(
    session: SessionDep,
    _current_user: PlatformAdminUserDep,
    audit: AuditDep,
    payload: ServiceSettingsUpdate,
) -> ServiceSettingsResponse:
    changes = org_settings_service.flatten_changes(payload.model_dump(exclude_unset=True))
    overrides = await app_settings_service.update_service_overrides(session, changes)
    await audit(
        "settings.update",
        payload=org_settings_service.audit_scope_payload(sorted(changes), None),
        organization_id=None,
    )
    return ServiceSettingsResponse.model_validate(
        await app_settings_payload.service_settings_payload(session, overrides)
    )


@router.post("/ai/test", response_model=SettingsTestResponse)
async def test_platform_ai_settings(
    session: SessionDep,
    _current_user: PlatformAdminUserDep,
    payload: AiSettingsTestRequest,
) -> SettingsTestResponse:
    """Probe the operator's AI provider (what organizations inherit)."""
    config = await app_settings_service.get_ai_config(session, org_id=None)
    # End the read transaction: no connection is held open across the probe.
    await session.commit()
    return await settings_probe.probe_ai(config, payload.prompt)


@router.post("/email/test", response_model=SettingsTestResponse)
async def test_platform_email_settings(
    session: SessionDep,
    current_user: PlatformAdminUserDep,
    payload: EmailSettingsTestRequest,
) -> SettingsTestResponse:
    """Send one probe through the operator's relay: the one account mail uses."""
    config = await app_settings_service.get_operator_email_config(session)
    recipient = payload.recipient or current_user.email
    # End the read transaction: no connection is held open across the SMTP send.
    await session.commit()
    return await settings_probe.probe_email(config, recipient)


@router.get("/telemetry", response_model=TelemetryStatusResponse)
async def get_telemetry(
    session: SessionDep,
    _current_user: PlatformAdminUserDep,
) -> TelemetryStatusResponse:
    """The usage ping: whether it is sent (and if not, why), where to, and what it last held."""
    return TelemetryStatusResponse.model_validate(await telemetry_service.status(session))
