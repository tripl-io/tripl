"""Scoped runtime settings stored in ``app_settings`` (operator and organization).

Operator scope (``organization_id IS NULL``) overrides env for all editable fields.
Organization scope overrides ``ORG_FIELDS``, merged with operator settings by
:mod:`tripl.services.orgs.org_settings_merge`. A self-hosted default organization
is the operator scope (:func:`settings_scope_for`).

Secrets are encrypted at rest and exposed only as ``*_configured`` booleans. On a DB
error the sync operator readers fall back to env. Organization and per-project
readers fail closed (AI and mail off, row limits re-raise), because env holds the
operator's keys. All DB read failures increment ``tripl_settings_read_failures_total``.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tripl import crypto
from tripl.config import Settings, refused_photo_mime, settings
from tripl.context import current_org_id
from tripl.jobs import db as jobs_db
from tripl.models.app_setting import AI_SETTINGS_KEY, SERVICE_SETTINGS_KEY, AppSetting
from tripl.models.project import Project
from tripl.observability.metrics import settings_read_failures_total
from tripl.outbound.smtp import EmailConfig
from tripl.services.settings.app_settings_ai import (
    AI_CONFIG_FIELDS,
    AiConfig,
    ai_config_for,
    disabled_ai_config,
    env_ai_config,
)
from tripl.services.settings.app_settings_core import (
    _ENV_BEFORE_STARTUP_APPLY,
    _operator_setting,
    _org_setting,
    _reject_startup_breaking_overrides,
    apply_org_override_changes,
    build_service_values,
    get_org_overrides,
    get_org_overrides_sync,
    get_service_overrides,
    get_service_overrides_sync,
    require_operator_secrets_for_new_origins,
    settings_scope_for,
)
from tripl.services.settings.app_settings_email import (
    _email_config_of,
    disabled_email_config,
    email_config_for,
    env_email_config,
)
from tripl.services.settings.app_settings_fields import (
    EDITABLE_FIELDS,
    SECRET_FIELDS,
    STARTUP_APPLIED_FIELDS,
)
from tripl.services.settings.app_settings_payload import service_settings_payload
from tripl.services.settings.app_settings_runtime import (
    RuntimeConfig,
    _runtime_config_from,
    env_runtime_config,
)
from tripl.services.settings.app_settings_sources import ResolvedSettings, resolve_settings

logger = logging.getLogger(__name__)


async def get_row_limit_defaults(
    session: AsyncSession, *, org_id: uuid.UUID | None = None
) -> RuntimeConfig:
    """The effective row caps: the organization's (clamped), else operator, else env.

    ``org_id`` may be omitted: row limits are not secrets, so an unscoped read
    only answers with the operator's caps.
    """
    return _runtime_config_from((await resolve_for_org(session, org_id)).values)


async def resolve_for_org(session: AsyncSession, org_id: uuid.UUID | None) -> ResolvedSettings:
    """The effective settings an organization runs with (``None``: the operator's).

    No env fallback on a database error: the exception propagates, so an
    organization's request fails rather than running on the operator's keys.
    """
    return await session.run_sync(resolve_for_org_sync, org_id)


def resolve_for_org_sync(session: Session, org_id: uuid.UUID | None) -> ResolvedSettings:
    operator = get_service_overrides_sync(session)
    scope = settings_scope_for(org_id)
    if scope is None:
        return resolve_settings(operator, None)
    return resolve_settings(operator, get_org_overrides_sync(session, scope), org_scope=scope)


async def get_ai_config(session: AsyncSession, *, org_id: uuid.UUID | None) -> AiConfig:
    """The AI config an organization's call runs with.

    ``org_id`` is required: ``None`` is the operator's own config and must be
    asked for explicitly, so a call site cannot forget its organization and
    quietly borrow the operator's key.
    """
    return ai_config_for(await resolve_for_org(session, org_id))


async def get_email_config(session: AsyncSession, *, org_id: uuid.UUID | None) -> EmailConfig:
    """The async twin of ``get_email_config_sync``, for request-path callers."""
    resolved = await resolve_for_org(session, org_id)
    if not resolved.guarded_hosts:
        return _email_config_of(resolved)
    return await asyncio.to_thread(email_config_for, resolved)


async def get_service_settings(session: AsyncSession) -> dict[str, Any]:
    return await service_settings_payload(session, await get_service_overrides(session))


def _open_sync_session() -> Session:
    return jobs_db.SyncSessionLocal()


def _resolve_sync(session: Session | None, org_id: uuid.UUID | None) -> ResolvedSettings:
    if session is not None:
        return resolve_for_org_sync(session, org_id)
    with _open_sync_session() as own_session:
        return resolve_for_org_sync(own_session, org_id)


def get_ai_config_sync(session: Session | None = None, *, org_id: uuid.UUID | None) -> AiConfig:
    """Sync twin of :func:`get_ai_config` for workers.

    On DB failure, operator scope falls back to env; org scope fails closed
    with AI disabled so orgs never borrow the operator's API key.
    """
    try:
        return ai_config_for(_resolve_sync(session, org_id))
    except Exception:
        settings_read_failures_total.labels(section="ai").inc()
        if settings_scope_for(org_id) is not None:
            logger.warning(
                "AI disabled for org %s: app_settings read failed", org_id, exc_info=True
            )
            return disabled_ai_config()
        logger.warning("Falling back to env AI config: app_settings read failed", exc_info=True)
        return env_ai_config()


def get_email_config_sync(
    session: Session | None = None, *, org_id: uuid.UUID | None
) -> EmailConfig:
    """Sync twin of :func:`get_email_config`; fails closed for an organization."""
    try:
        return email_config_for(_resolve_sync(session, org_id))
    except Exception:
        settings_read_failures_total.labels(section="email").inc()
        if settings_scope_for(org_id) is not None:
            logger.warning(
                "Email disabled for org %s: app_settings read failed", org_id, exc_info=True
            )
            return disabled_email_config()
        logger.warning("Falling back to env email config: app_settings read failed", exc_info=True)
        return env_email_config()


def get_runtime_config_sync(
    session: Session | None = None, *, org_id: uuid.UUID | None = None
) -> RuntimeConfig:
    """``app_base_url`` (always the operator's) and the row-limit defaults.

    ``org_id`` gives the organization's row limits; omitted, the operator's.
    An organization scope re-raises a read failure instead of using env limits.
    """
    try:
        return _runtime_config_from(_resolve_sync(session, org_id).values)
    except Exception:
        settings_read_failures_total.labels(section="runtime").inc()
        if settings_scope_for(org_id) is not None:
            logger.warning("Row limits for org %s unreadable: app_settings read failed", org_id)
            raise
        logger.warning(
            "Falling back to env runtime config: app_settings read failed", exc_info=True
        )
        return env_runtime_config()


async def get_embedding_config(session: AsyncSession, *, org_id: uuid.UUID | None) -> AiConfig:
    """Return the search-embedding config for ``org_id`` (required keyword arg).

    Only ``search_embedding*`` fields should be read by callers; each org owns
    its vector provenance via ``embedding_service.embedding_provenance``.
    """
    return await get_ai_config(session, org_id=org_id)


def get_embedding_config_sync(
    session: Session | None = None, *, org_id: uuid.UUID | None
) -> AiConfig:
    """Sync twin of :func:`get_embedding_config` for the search worker; fails closed."""
    return get_ai_config_sync(session, org_id=org_id)


async def project_org_id(session: AsyncSession, project_id: uuid.UUID) -> uuid.UUID | None:
    """The organization a project belongs to, read from the database."""
    org_id: uuid.UUID | None = await session.scalar(
        select(Project.organization_id).where(Project.id == project_id)
    )
    return org_id


async def get_embedding_config_for_project(
    session: AsyncSession, project_id: uuid.UUID
) -> AiConfig:
    """The embedding config of the organization owning ``project_id``; off if unknown."""
    org_id = await project_org_id(session, project_id)
    if org_id is None:
        return disabled_ai_config()
    return await get_embedding_config(session, org_id=org_id)


async def get_search_embedding_config(session: AsyncSession, *, project_id: uuid.UUID) -> AiConfig:
    """Return the embedding config for ``project_id``'s owning organization.

    Fails closed (semantic search off) if the project is unknown or the bound
    request org differs from the project's org so queries never cross vector
    spaces or spend another org's API key.
    """
    org_id = await project_org_id(session, project_id)
    if org_id is None:
        return disabled_ai_config()
    bound = current_org_id()
    if bound is not None and bound != org_id:
        return disabled_ai_config()
    return await get_embedding_config(session, org_id=org_id)


def get_embedding_config_for_project_sync(
    session: Session | None, project_id: uuid.UUID
) -> AiConfig:
    """Sync twin of :func:`get_embedding_config_for_project` (worker paths)."""
    return get_ai_config_for_project_sync(session, project_id)


def project_org_id_sync(session: Session | None, project_id: uuid.UUID) -> uuid.UUID | None:
    """The organization a project belongs to, read from the database (worker paths)."""
    stmt = select(Project.organization_id).where(Project.id == project_id)
    if session is not None:
        return session.scalar(stmt)
    with _open_sync_session() as own_session:
        return own_session.scalar(stmt)


def get_ai_config_for_project_sync(session: Session | None, project_id: uuid.UUID) -> AiConfig:
    """The AI config of the organization owning ``project_id``; AI off if unknown."""
    try:
        org_id = project_org_id_sync(session, project_id)
    except Exception:  # noqa: BLE001
        settings_read_failures_total.labels(section="ai").inc()
        logger.warning("AI disabled: cannot read the organization of project %s", project_id)
        return disabled_ai_config()
    if org_id is None:
        return disabled_ai_config()
    return get_ai_config_sync(session, org_id=org_id)


def get_email_config_for_project_sync(
    session: Session | None, project_id: uuid.UUID
) -> EmailConfig:
    """The email config of the organization owning ``project_id``; no relay if unknown."""
    try:
        org_id = project_org_id_sync(session, project_id)
    except Exception:  # noqa: BLE001
        settings_read_failures_total.labels(section="email").inc()
        logger.warning("Email disabled: cannot read the organization of project %s", project_id)
        return disabled_email_config()
    if org_id is None:
        return disabled_email_config()
    return get_email_config_sync(session, org_id=org_id)


async def get_operator_email_config(session: AsyncSession) -> EmailConfig:
    """The operator's relay, for account mail sent from a request."""
    return await get_email_config(session, org_id=None)


async def get_registration_mode(session: AsyncSession) -> str:
    """Return effective self-service registration mode (DB override over env).

    Read per request so toggling registration takes effect immediately without
    restarting. Returns a value from :data:`tripl.config.REGISTRATION_MODES`.
    """
    values = build_service_values(await get_service_overrides(session))
    return str(values["registration_mode"])


def _without_refused_photo_mime(overrides: dict[str, Any]) -> dict[str, Any]:
    """Strip non-raster entries from stored ``photo_allowed_mime`` overrides.

    Prevents legacy unsafe entries (such as SVG or HTML) from failing startup
    validation and discarding all other startup-applied overrides.
    """
    stored = overrides.get("photo_allowed_mime")
    if not isinstance(stored, str):
        return overrides
    refused = refused_photo_mime(stored.split(","))
    if not refused:
        return overrides
    logger.warning(
        "Ignoring stored photo_allowed_mime entries that are not raster image types: %s",
        ", ".join(refused),
    )
    kept = [
        item.strip()
        for item in stored.split(",")
        if item.strip() and item.strip().lower() not in refused
    ]
    return {**overrides, "photo_allowed_mime": ",".join(kept) or None}


def apply_startup_service_overrides(session: Session | None = None) -> list[str]:
    """Apply persisted Security, Storage, and Observability overrides onto ``settings``.

    Must run at process startup, before middleware, rate limiters, logging and
    metrics are wired: they read ``settings`` once, so a later apply misses them.
    Returns the applied fields: none if the DB is unreachable or they are refused.
    """
    try:
        if session is not None:
            overrides = get_service_overrides_sync(session)
        else:
            with jobs_db.SyncSessionLocal() as own_session:
                overrides = get_service_overrides_sync(own_session)
    except Exception:
        logger.warning(
            "Startup service-override apply skipped: app_settings read failed",
            exc_info=True,
        )
        return []

    overrides = _without_refused_photo_mime(overrides)
    candidate_values = {
        field: overrides[field]
        for field in STARTUP_APPLIED_FIELDS
        if overrides.get(field) is not None and hasattr(settings, field)
    }
    try:
        validated = Settings.model_validate({**settings.model_dump(), **candidate_values})
    except ValidationError as exc:
        logger.error("Ignoring invalid stored service overrides: %s", exc)
        return []

    applied: list[str] = []
    previous: dict[str, Any] = {}
    for field in STARTUP_APPLIED_FIELDS:
        value = overrides.get(field)
        if value is None or not hasattr(settings, field):
            continue
        previous[field] = getattr(settings, field)
        setattr(settings, field, getattr(validated, field))
        applied.append(field)

    # Stored overrides must not prevent boot in production: roll back to env
    # config if overrides introduce new ``production_problems()`` so the
    # operator can still start the app and fix them in instance settings.
    if applied and not settings.debug:
        with_overrides = settings.production_problems()
        if with_overrides:
            # Compare against env-only config: a deployment that was already
            # unready must still fail on its own merits, with the operator's
            # intended settings in place. Only roll back what the OVERRIDES break.
            for field, value in previous.items():
                setattr(settings, field, value)
            introduced = [p for p in with_overrides if p not in settings.production_problems()]
            if not introduced:
                for field in applied:
                    setattr(settings, field, getattr(validated, field))
            else:
                logger.error(
                    "Ignoring %d stored service override(s) — applying them would stop "
                    "this process from starting. Falling back to environment "
                    "configuration; correct or clear them under Settings -> Instance. "
                    "Fields: %s. Problems: %s",
                    len(applied),
                    ", ".join(sorted(applied)),
                    "; ".join(introduced),
                )
                return []

    if applied:
        # The apply lasts for the life of the process: only the rollback above restores
        # ``settings``, and it returns first. Keep the replaced env values so that
        # clearing an override later reports the env value, not the deleted override.
        # ``setdefault``: only the first apply in a process saw the env value.
        for field, env_value in previous.items():
            _ENV_BEFORE_STARTUP_APPLY.setdefault(field, env_value)
        logger.info("Applied %d service override(s) onto settings at startup", len(applied))
    return applied


async def update_service_overrides(
    session: AsyncSession,
    changes: dict[str, Any],
) -> dict[str, Any]:
    row = await session.scalar(_operator_setting(SERVICE_SETTINGS_KEY))
    overrides: dict[str, Any] = (
        dict(row.value) if row is not None and isinstance(row.value, dict) else {}
    )
    stored = await get_service_overrides(session)

    for key, value in changes.items():
        if key not in EDITABLE_FIELDS:
            continue
        if value is None or (key in SECRET_FIELDS and value == ""):
            overrides.pop(key, None)
            continue
        overrides[key] = crypto.encrypt_value(str(value)) if key in SECRET_FIELDS else value

    _reject_startup_breaking_overrides(overrides)

    # Remove touched AI fields from the legacy ``key="ai"`` row too. Reads merge that
    # row under the service row, so a cleared field (an API key included) would
    # otherwise come back with its legacy value.
    legacy_row = await session.scalar(_operator_setting(AI_SETTINGS_KEY))
    legacy: dict[str, Any] = (
        dict(legacy_row.value)
        if legacy_row is not None and isinstance(legacy_row.value, dict)
        else {}
    )
    for key in changes:
        if key in AI_CONFIG_FIELDS:
            legacy.pop(key, None)

    # Refuses a stored secret moving to a new origin, before anything is written.
    require_operator_secrets_for_new_origins(stored, {**legacy, **overrides}, changes)

    if row is None:
        row = AppSetting(key=SERVICE_SETTINGS_KEY, value=overrides, organization_id=None)
        session.add(row)
    else:
        row.value = overrides

    if legacy_row is not None and isinstance(legacy_row.value, dict):
        legacy_row.value = legacy

    await session.commit()
    return await get_service_overrides(session)


async def update_org_overrides(
    session: AsyncSession,
    org_scope: uuid.UUID,
    changes: dict[str, Any],
) -> dict[str, Any]:
    """Write an organization's own overrides (ORG_FIELDS only; the caller validates).

    Same sparse semantics as the operator document: ``None`` clears a field, an
    empty secret clears it too, anything else is stored (secrets encrypted).
    Returns the organization's raw overrides after the write.
    """
    row = await session.scalar(_org_setting(SERVICE_SETTINGS_KEY, org_scope))
    overrides = apply_org_override_changes(
        dict(row.value) if row is not None and isinstance(row.value, dict) else {}, changes
    )
    if row is None:
        session.add(
            AppSetting(key=SERVICE_SETTINGS_KEY, value=overrides, organization_id=org_scope)
        )
    else:
        row.value = overrides
    await session.commit()
    return await get_org_overrides(session, org_scope)
