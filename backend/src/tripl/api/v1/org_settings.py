"""Organization settings routes under ``/api/v1/orgs/{org}/settings``.

Not in ``ORG_REWRITE_PREFIXES``; gated on path org (404 before 403 for
strangers). Owners/admins manage settings, AI/email probes, and tracker
defaults (browser session); any member may read ``/row-limits`` and
``/photo-limits``.

An organization's own storage must be a GCS bucket with its own service-account
JSON, or the local backend when self-hosted. Limits above the operator's are
refused. A change of its embedding model is probed and reindexes only its own
projects. Values fall back from organization to operator to environment. On a
self-hosted instance the default organization writes the operator's own values,
which other organizations inherit, so mail relay, AI endpoint, embedding and
photo fields there need a platform admin (403).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from tripl.api.audit import AuditDep
from tripl.api.deps import (
    ManagedOrgDep,
    PathOrgAdminUserDep,
    PathOrgMemberUserDep,
    SessionDep,
)
from tripl.schemas.app_settings import (
    AiSettingsTestRequest,
    EmailSettingsTestRequest,
    OrgSettingsResponse,
    OrgSettingsUpdate,
    OrgTrackerDefaultsResponse,
    OrgTrackerDefaultsUpdate,
    RowLimitDefaultsResponse,
    SettingsTestResponse,
)
from tripl.schemas.event_photo import PhotoLimitsResponse
from tripl.services.orgs import (
    org_settings_service,
    org_tracker_defaults_service,
    photo_storage_service,
)
from tripl.services.settings import app_settings_service, settings_probe

router = APIRouter(prefix="/orgs/{org}/settings", tags=["organizations"])


async def _payload(session: SessionDep, org: ManagedOrgDep) -> OrgSettingsResponse:
    body: dict[str, Any] = await org_settings_service.org_settings_payload(
        session, org_id=org.id, org_slug=org.slug
    )
    return OrgSettingsResponse.model_validate(body)


@router.get("", response_model=OrgSettingsResponse)
async def get_org_settings(
    session: SessionDep,
    _current_user: PathOrgAdminUserDep,
    org: ManagedOrgDep,
) -> OrgSettingsResponse:
    return await _payload(session, org)


@router.patch("", response_model=OrgSettingsResponse)
async def patch_org_settings(
    session: SessionDep,
    current_user: PathOrgAdminUserDep,
    audit: AuditDep,
    org: ManagedOrgDep,
    payload: OrgSettingsUpdate,
) -> OrgSettingsResponse:
    changes = org_settings_service.flatten_changes(payload.model_dump(exclude_unset=True))
    scope = await org_settings_service.write_org_changes(
        session, org.id, changes, is_platform_admin=current_user.is_platform_admin
    )
    await audit(
        "settings.update",
        target_name=org.slug,
        payload=org_settings_service.audit_scope_payload(sorted(changes), scope),
        # The organization's audit feed either way: on a self-hosted default
        # organization the values are the operator's, but it was this
        # organization's admin who changed them, here.
        organization_id=org.id,
    )
    return await _payload(session, org)


@router.put("", response_model=OrgSettingsResponse)
async def put_org_settings(
    session: SessionDep,
    current_user: PathOrgAdminUserDep,
    audit: AuditDep,
    org: ManagedOrgDep,
    payload: OrgSettingsUpdate,
) -> OrgSettingsResponse:
    """Identical to PATCH: a sparse override map, unset fields left untouched."""
    return await patch_org_settings(session, current_user, audit, org, payload)


@router.get("/row-limits", response_model=RowLimitDefaultsResponse)
async def get_org_row_limits(
    session: SessionDep,
    _current_user: PathOrgMemberUserDep,
    org: ManagedOrgDep,
) -> RowLimitDefaultsResponse:
    """The organization's effective row caps, readable by every member."""
    config = await app_settings_service.get_row_limit_defaults(session, org_id=org.id)
    return RowLimitDefaultsResponse(
        scan_row_limit_default=config.scan_row_limit_default,
        metrics_row_limit_default=config.metrics_row_limit_default,
    )


@router.get("/photo-limits", response_model=PhotoLimitsResponse)
async def get_org_photo_limits(
    session: SessionDep,
    _current_user: PathOrgMemberUserDep,
    org: ManagedOrgDep,
) -> PhotoLimitsResponse:
    """Return this organization's photo upload size and MIME limits (any member)."""
    policy = await photo_storage_service.policy_for_org(session, org.id)
    return PhotoLimitsResponse(
        photo_max_size_mb=policy.max_size_mb, photo_allowed_mime=list(policy.allowed_mime)
    )


@router.post("/ai/test", response_model=SettingsTestResponse)
async def test_org_ai_settings(
    session: SessionDep,
    _current_user: PathOrgAdminUserDep,
    org: ManagedOrgDep,
    payload: AiSettingsTestRequest,
) -> SettingsTestResponse:
    """Probe the AI provider THIS organization would use, with its saved values."""
    config = await app_settings_service.get_ai_config(session, org_id=org.id)
    # End the read transaction: no connection is held open across the probe.
    await session.commit()
    return await settings_probe.probe_ai(config, payload.prompt)


@router.post("/email/test", response_model=SettingsTestResponse)
async def test_org_email_settings(
    session: SessionDep,
    current_user: PathOrgAdminUserDep,
    org: ManagedOrgDep,
    payload: EmailSettingsTestRequest,
) -> SettingsTestResponse:
    """Send one probe through THIS organization's relay; always 200."""
    config = await app_settings_service.get_email_config(session, org_id=org.id)
    recipient = payload.recipient or current_user.email
    # End the read transaction: no connection is held open across the SMTP send.
    await session.commit()
    return await settings_probe.probe_email(config, recipient)


async def _tracker_payload(session: SessionDep, org: ManagedOrgDep) -> OrgTrackerDefaultsResponse:
    defaults = await org_tracker_defaults_service.get_org_tracker_defaults(session, org.id)
    return OrgTrackerDefaultsResponse.model_validate(
        org_tracker_defaults_service.payload(org.slug, defaults)
    )


@router.get("/trackers", response_model=OrgTrackerDefaultsResponse)
async def get_org_tracker_defaults(
    session: SessionDep,
    _current_user: PathOrgAdminUserDep,
    org: ManagedOrgDep,
) -> OrgTrackerDefaultsResponse:
    """Return this organization's Jira and Linear defaults (secrets as ``*_configured``)."""
    return await _tracker_payload(session, org)


@router.patch("/trackers", response_model=OrgTrackerDefaultsResponse)
async def patch_org_tracker_defaults(
    session: SessionDep,
    _current_user: PathOrgAdminUserDep,
    audit: AuditDep,
    org: ManagedOrgDep,
    payload: OrgTrackerDefaultsUpdate,
) -> OrgTrackerDefaultsResponse:
    """Set or clear (``null`` / ``""``) the organization's tracker defaults."""
    changes = {
        f"{section}_{field}": value
        for section, values in payload.model_dump(exclude_unset=True).items()
        if isinstance(values, dict)
        for field, value in values.items()
    }
    changed = await org_tracker_defaults_service.update_org_tracker_defaults(
        session, org.id, changes
    )
    await audit(
        "settings.update",
        target_name=org.slug,
        # Field names only: never a token.
        payload={
            **org_settings_service.audit_scope_payload(changed, org.id),
            "section": "trackers",
        },
        organization_id=org.id,
    )
    return await _tracker_payload(session, org)
