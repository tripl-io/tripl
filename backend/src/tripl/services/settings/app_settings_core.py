"""Stored overrides of the runtime settings: env values, flattening and storage reads.

Sibling of :mod:`tripl.services.settings.app_settings_service`; callers import these
names directly from here.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tripl import crypto, tenancy
from tripl.config import Settings, settings
from tripl.models.app_setting import AI_SETTINGS_KEY, SERVICE_SETTINGS_KEY, AppSetting
from tripl.models.organization import DEFAULT_ORG_ID
from tripl.services.settings.app_settings_fields import (
    EDITABLE_FIELDS,
    ORG_FIELDS,
    PROMPT_DEFAULTS,
    REPORTED_FIELDS,
    SECRET_FIELDS,
    STARTUP_APPLIED_FIELDS,
)
from tripl.services.settings.secret_origin import (
    normalize_host,
    require_secret_for_new_origin,
    url_origin,
)

# Records keep the facade's logger name, so log filters and captures that
# match ``tripl.services.settings.app_settings_service`` still see them.
logger = logging.getLogger("tripl.services.settings.app_settings_service")


# What the environment (or the built-in default) held for each field that
# ``apply_startup_service_overrides`` pinned onto ``settings`` at boot. Written
# there, read here; see that function for why nothing ever puts it back.
_ENV_BEFORE_STARTUP_APPLY: dict[str, Any] = {}


def env_service_values() -> dict[str, Any]:
    """Every editable service setting from env/default settings only.

    "env only" is not the same as "whatever ``settings`` holds right now". For a
    STARTUP_APPLIED_FIELDS field whose override was applied at boot, the singleton
    permanently carries the OVERRIDE's value, so once that override is cleared
    the singleton is no longer a witness for anything the environment delivered —
    it would report the deleted value and ``_setting_source`` would badge it
    "Env", crediting a variable that may not exist.
    """
    values: dict[str, Any] = {
        field: getattr(settings, field)
        for field in REPORTED_FIELDS
        if field in Settings.model_fields
    }
    values.update(
        PROMPT_DEFAULTS,
        smtp_security=settings.resolved_smtp_security(),
        ai_api_key=settings.resolved_ai_api_key(),
        search_embedding_api_key=settings.resolved_search_embedding_api_key(),
        # Organization-only (F20 PR11): the operator's GCS credentials are
        # GCS_PHOTO_CREDENTIALS_PATH or the server's ambient identity.
        gcs_photo_credentials_json="",
    )
    # Last, and unconditionally: a startup-applied override is still an override,
    # and ``build_service_values`` writes it back over this a moment later. What
    # this restores is the answer for a field whose override was CLEARED.
    values.update(_ENV_BEFORE_STARTUP_APPLY)
    return values


def _decrypt_override(key: str, value: Any) -> str | None:
    try:
        return crypto.decrypt_value(str(value))
    except crypto.InvalidToken:
        logger.warning("Cannot decrypt stored %s override; using env value", key)
        return None


def build_service_values(overrides: dict[str, Any]) -> dict[str, Any]:
    values = env_service_values()
    for key, value in overrides.items():
        if key not in EDITABLE_FIELDS or value is None:
            continue
        if key in SECRET_FIELDS:
            decrypted = _decrypt_override(key, value)
            if decrypted is not None:
                values[key] = decrypted
            continue
        values[key] = value
    return values


def _operator_setting(key: str) -> Select[AppSetting]:
    """The OPERATOR-scope row for ``key`` — the only scope anything reads today.

    ``app_settings`` is unique per scope, not per key (F20): an organization may
    hold its own row under the same key. Every lookup therefore names the scope,
    so an organization's override can never be picked up as the instance's.
    """
    return select(AppSetting).where(AppSetting.key == key, AppSetting.organization_id.is_(None))


def _get_overrides_for_key(session: Session, key: str) -> dict[str, Any]:
    row = session.scalar(_operator_setting(key))
    if row is None or not isinstance(row.value, dict):
        return {}
    return dict(row.value)


async def get_service_overrides(session: AsyncSession) -> dict[str, Any]:
    return await session.run_sync(get_service_overrides_sync)


def get_service_overrides_sync(session: Session) -> dict[str, Any]:
    # ``ai`` is a legacy read path from the initial AI-only version. The
    # canonical ``service`` document wins when both contain a field.
    legacy_ai = _get_overrides_for_key(session, AI_SETTINGS_KEY)
    service = _get_overrides_for_key(session, SERVICE_SETTINGS_KEY)
    return {**legacy_ai, **service}


# ── organization scope (F20 PR9) ────────────────────────────────────────────


def settings_scope_for(org_id: uuid.UUID | None) -> uuid.UUID | None:
    """The ``app_settings`` scope an organization's values live in; ``None`` = operator.

    On a single-team instance the default organization IS the operator scope
    (critique #17): its admins editing SMTP there must still change the relay
    that password-reset mail goes through, and nothing about a single-team
    instance changes when organizations arrive. Every other organization — and
    the default one on a multi-tenant instance — has its own scope.
    """
    if org_id is None:
        return None
    if not tenancy.multi_tenant() and org_id == DEFAULT_ORG_ID:
        return None
    return org_id


def _org_setting(key: str, org_id: uuid.UUID) -> Select[AppSetting]:
    return select(AppSetting).where(AppSetting.key == key, AppSetting.organization_id == org_id)


async def get_org_overrides(session: AsyncSession, org_id: uuid.UUID) -> dict[str, Any]:
    return await session.run_sync(get_org_overrides_sync, org_id)


def get_org_overrides_sync(session: Session, org_id: uuid.UUID) -> dict[str, Any]:
    """The organization's own stored overrides (raw: secrets still encrypted)."""
    row = session.scalar(_org_setting(SERVICE_SETTINGS_KEY, org_id))
    if row is None or not isinstance(row.value, dict):
        return {}
    return {key: value for key, value in row.value.items() if key in ORG_FIELDS}


def _org_values(org_overrides: Mapping[str, Any]) -> dict[str, Any]:
    """An organization's stored overrides, decrypted, ORG_FIELDS only.

    A secret that no longer decrypts is dropped — and, being part of a
    credential group, its group stays the organization's with an empty key,
    never the operator's.
    """
    values: dict[str, Any] = {}
    for key, value in org_overrides.items():
        if key not in ORG_FIELDS or value is None:
            continue
        if key in SECRET_FIELDS:
            decrypted = _decrypt_override(key, value)
            values[key] = decrypted if decrypted is not None else ""
            continue
        values[key] = value
    return values


def _reject_startup_breaking_overrides(overrides: dict[str, Any]) -> None:
    """Refuse a security override that would stop the next boot.

    ``apply_startup_service_overrides`` now ignores such a value rather than
    letting it brick the instance, but silently dropping what the operator just
    saved is its own kind of lie. Rejecting at save time is the honest half:
    they find out while they are still looking at the form.
    """
    try:
        candidate = Settings.model_validate(
            {
                **settings.model_dump(),
                **{
                    field: overrides[field]
                    for field in STARTUP_APPLIED_FIELDS
                    if overrides.get(field) is not None
                },
            }
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if settings.debug:
        return
    # Only what THIS change breaks. A deployment that is already missing, say,
    # SECRET_KEY must not have every unrelated settings save rejected on top.
    introduced = [
        p for p in candidate.production_problems() if p not in settings.production_problems()
    ]
    if introduced:
        raise HTTPException(
            status_code=422,
            detail="These settings would stop the app from starting:\n  - "
            + "\n  - ".join(introduced),
        )


def _smtp_origin(values: Mapping[str, Any]) -> object:
    port = values.get("smtp_port") or Settings.model_fields["smtp_port"].default
    return normalize_host(str(values.get("smtp_host") or "")), int(port)


def _base_url_origin(field: str) -> Callable[[Mapping[str, Any]], object]:
    def origin(values: Mapping[str, Any]) -> object:
        url = str(values.get(field) or Settings.model_fields[field].default)
        return url_origin(url) or url

    return origin


# (stored secret, where it is sent, the 422 detail). An unset endpoint is the
# built-in default: a group that still holds the organization's secret never
# falls back to the operator's address.
_ORG_SECRET_ORIGINS: tuple[tuple[str, Callable[[Mapping[str, Any]], object], str], ...] = (
    (
        "smtp_password",
        _smtp_origin,
        "SMTP password must be entered again: the stored password is only sent to the "
        "SMTP host and port it was saved for.",
    ),
    (
        "ai_api_key",
        _base_url_origin("ai_base_url"),
        "AI API key must be entered again: the stored key is only sent to the AI base URL "
        "it was saved for.",
    ),
    (
        "search_embedding_api_key",
        _base_url_origin("search_embedding_base_url"),
        "Embedding API key must be entered again: the stored key is only sent to the "
        "embeddings base URL it was saved for.",
    ),
)


def apply_org_override_changes(
    overrides: Mapping[str, Any], changes: Mapping[str, Any]
) -> dict[str, Any]:
    """An organization's stored overrides after ``changes`` (a new dict).

    ``None`` clears a field, an empty secret clears it too, anything else is
    stored (secrets encrypted). Keys outside :data:`ORG_FIELDS` are ignored.

    422 when the change would send a stored secret to another origin and the
    request does not carry that secret again. An inherited secret needs no
    check: the credential groups never give it to an organization's endpoint.
    """
    result = dict(overrides)
    for key, value in changes.items():
        if key not in ORG_FIELDS:
            continue
        if value is None or (key in SECRET_FIELDS and value == ""):
            result.pop(key, None)
            continue
        result[key] = crypto.encrypt_value(str(value)) if key in SECRET_FIELDS else value
    for secret, origin, detail in _ORG_SECRET_ORIGINS:
        require_secret_for_new_origin(
            secret_stored=secret in overrides,
            secret_given=secret in changes,
            stored_origin=origin(overrides),
            new_origin=origin(result),
            detail=detail,
        )
    return result


def require_operator_secrets_for_new_origins(
    stored: dict[str, Any], result: dict[str, Any], changes: Mapping[str, Any]
) -> None:
    """The operator's twin of the check in :func:`apply_org_override_changes`.

    Operator overrides sit on top of the environment, so an unset endpoint is
    the environment's, and both sides are compared as resolved values.
    """
    before = build_service_values(stored)
    after = build_service_values(result)
    for secret, origin, detail in _ORG_SECRET_ORIGINS:
        require_secret_for_new_origin(
            secret_stored=secret in stored,
            secret_given=secret in changes,
            stored_origin=origin(before),
            new_origin=origin(after),
            detail=detail,
        )
