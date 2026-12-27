"""Organization-facing settings view, validation, and writes.

- :func:`org_settings_payload` returns effective values, provenance, inherited
  baseline, and operator ceilings (with inherited operator identifiers redacted).
- :func:`write_org_changes` validates org writes: public hosts (https for AI and
  embedding endpoints), operator ceilings, narrowed MIME types, GCS service-account
  pinning, and live embedding-dimension probing (queuing an org-only reindex if
  identity changes).
- Self-hosted default org writes target the operator document; credential
  groups and photo ceilings still require a platform admin.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import tenancy
from tripl.alerting_validation import reject_private_host
from tripl.config import refused_photo_mime, settings
from tripl.core.google_service_account import (
    GOOGLE_TOKEN_URI,
    GOOGLE_UNIVERSE_DOMAIN,
    UnsafeServiceAccount,
    pinned_service_account_info,
)
from tripl.jobs.catalog import REINDEX_ORG_SEARCH_DOCUMENTS
from tripl.jobs.queue import enqueue_now
from tripl.models.organization import Organization
from tripl.services.orgs import org_storage_csp
from tripl.services.orgs.org_settings_merge import (
    CEILING_FIELDS,
    CREDENTIAL_GROUPS,
    EMBEDDING_GROUP,
    GROUP_SWITCHES,
    STORAGE_GROUP,
    split_list,
)
from tripl.services.orgs.photo_storage_service import policy_for_org
from tripl.services.search import embedding_service
from tripl.services.settings import (
    app_settings_ai,
    app_settings_core,
    app_settings_service,
    app_settings_sources,
)
from tripl.services.settings.app_settings_fields import (
    AI_CHAT_FIELDS,
    EMAIL_FIELDS,
    EMBEDDING_FIELDS,
    ORG_FIELDS,
    STORAGE_ORG_FIELDS,
    section_payload,
)
from tripl.services.settings.app_settings_sources import ResolvedSettings

logger = logging.getLogger(__name__)

#: Response sections of the organization view, and the fields in each.
ORG_SECTIONS: dict[str, tuple[str, ...]] = {
    "limits": ("scan_row_limit_default", "metrics_row_limit_default"),
    "email": EMAIL_FIELDS,
    "ai": AI_CHAT_FIELDS,
    "search": EMBEDDING_FIELDS,
    "storage": STORAGE_ORG_FIELDS,
}


#: The credential-group fields (SMTP relay, AI endpoint, embedding endpoint,
#: with their secrets) and the group switches (whether search text goes to the
#: embedding endpoint at all). In the OPERATOR scope these are instance-wide:
#: password-reset and invitation mail go through the operator relay, and other
#: organizations inherit the rest.
CREDENTIAL_FIELDS: frozenset[str] = frozenset(
    {
        *(field for group in CREDENTIAL_GROUPS for field in group),
        *GROUP_SWITCHES.values(),
    }
)

#: Fields requiring a platform admin when writing the operator scope via a
#: self-hosted default org: credential groups (shared relays/endpoints/buckets)
#: plus photo size and MIME ceilings that bound every tenant.
OPERATOR_ALIAS_PLATFORM_FIELDS: frozenset[str] = CREDENTIAL_FIELDS | {
    "photo_max_size_mb",
    "photo_allowed_mime",
}

#: Service-account JSON is org-only; operator GCS uses a path or ambient identity.
OPERATOR_GCS_CREDENTIALS_READ_ONLY = (
    "The operator's GCS credentials are set by GCS_PHOTO_CREDENTIALS_PATH (or the "
    "server's identity), not in settings."
)
HOSTED_LOCAL_STORAGE_REFUSED = (
    "Organizations on a hosted instance store photos in a GCS bucket of their own "
    "or use the platform's storage; the local backend is the server's disk."
)

#: GCS bucket naming (cloud.google.com/storage/docs/buckets#naming), loosely.
_BUCKET_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]$")
_REQUIRED_CREDENTIAL_KEYS: tuple[str, ...] = ("type", "client_email", "private_key")

#: The operator's embedding endpoint is ``SEARCH_EMBEDDING_BASE_URL``, never a
#: stored value; a self-hosted default organization writes the operator scope.
OPERATOR_EMBEDDING_URL_READ_ONLY = (
    "The operator's embedding endpoint is set by SEARCH_EMBEDDING_BASE_URL, not in settings."
)

#: The 403 detail of :func:`require_operator_credential_writer`; the same text as
#: ``api.deps.PLATFORM_ADMIN_REQUIRED`` (services do not import the API layer).
PLATFORM_ADMIN_REQUIRED = "Platform admin required"

#: The operator's identifiers an organization admin is not shown when it merely
#: INHERITS the group: some providers use a key id as the SMTP username, and the
#: embedding endpoint is the operator's infrastructure.
_REDACTED_INHERITED_FIELDS: tuple[str, ...] = (
    "smtp_username",
    "search_embedding_base_url",
    # Hide the operator's GCS bucket name when inherited.
    "gcs_photo_bucket",
)


def require_operator_credential_writer(
    changes: Mapping[str, Any], *, is_platform_admin: bool
) -> None:
    """Raise 403 unless a platform admin writes operator credential or ceiling fields.

    Applies to self-hosted default org writes (the operator alias) so org admins
    cannot alter instance-wide mail relays, shared AI endpoints, or photo limits.
    """
    if not is_platform_admin and not OPERATOR_ALIAS_PLATFORM_FIELDS.isdisjoint(changes):
        raise HTTPException(status_code=403, detail=PLATFORM_ADMIN_REQUIRED)


def flatten_changes(sections: Mapping[str, Any]) -> dict[str, Any]:
    """Flatten sectioned org settings updates into a single key-value dict."""
    changes: dict[str, Any] = {}
    for value in sections.values():
        if isinstance(value, dict):
            changes.update(value)
    return changes


def _redact_inherited(
    values: Mapping[str, Any], sources: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """``values`` with the operator's inherited identifiers blanked.

    ``sources`` ``None``: every value is inherited (the ``inherited`` block);
    otherwise only a field whose source is the operator's (not ``org``,
    ``default`` or ``disabled``) is blanked.
    """
    redacted = dict(values)
    for field in _REDACTED_INHERITED_FIELDS:
        if sources is None or sources.get(field) not in {"org", "default", "disabled"}:
            redacted[field] = ""
    return redacted


def _section_values(values: Mapping[str, Any]) -> dict[str, Any]:
    sections = {
        section: section_payload(fields, values) for section, fields in ORG_SECTIONS.items()
    }
    sections["search"]["search_embedding_dimensions"] = settings.search_embedding_dimensions
    return sections


@dataclass(frozen=True)
class OrgSettingsView:
    resolved: ResolvedSettings
    inherited: ResolvedSettings
    operator: ResolvedSettings


async def _view(session: AsyncSession, org_id: uuid.UUID) -> OrgSettingsView:
    operator_overrides = await app_settings_core.get_service_overrides(session)
    scope = app_settings_core.settings_scope_for(org_id)
    operator = app_settings_sources.resolve_settings(operator_overrides, None)
    if scope is None:
        return OrgSettingsView(resolved=operator, inherited=operator, operator=operator)
    org_overrides = await app_settings_core.get_org_overrides(session, scope)
    return OrgSettingsView(
        resolved=app_settings_sources.resolve_settings(
            operator_overrides, org_overrides, org_scope=scope
        ),
        inherited=app_settings_sources.resolve_settings(operator_overrides, {}, org_scope=scope),
        operator=operator,
    )


async def org_settings_payload(
    session: AsyncSession, *, org_id: uuid.UUID, org_slug: str
) -> dict[str, Any]:
    """The organization's settings view; the body of ``OrgSettingsResponse``."""
    view = await _view(session, org_id)
    resolved = view.resolved
    if resolved.org_scope is None:
        own_values: Mapping[str, Any] = resolved.values
        inherited_values: Mapping[str, Any] = view.inherited.values
    else:
        # An organization is told THAT it inherits the operator's relay, not
        # the operator's login to it (the ``*_configured`` flags already stand
        # in for the secrets).
        own_values = _redact_inherited(resolved.values, resolved.sources)
        inherited_values = _redact_inherited(view.inherited.values)
    sources = {
        f"{section}.{field}": resolved.sources[field]
        for section, section_fields in ORG_SECTIONS.items()
        for field in section_fields
    }
    return {
        "organization": org_slug,
        "scope": "operator" if resolved.org_scope is None else "organization",
        "operator_fallback": settings.org_settings_operator_fallback,
        **_section_values(own_values),
        "inherited": _section_values(inherited_values),
        "ceilings": {field: view.operator.values[field] for field in CEILING_FIELDS},
        "storage_limits": {
            "operator_allowed_mime": split_list(view.operator.values["photo_allowed_mime"]),
            "local_backend_allowed": local_backend_allowed(resolved.org_scope),
        },
        "overridden_fields": [f for f in resolved.overridden_fields if f in ORG_FIELDS],
        "sources": sources,
    }


def _check_public_url(value: Any, field: str) -> None:
    if not value:
        return
    parsed = urlparse(str(value))
    # An organization's AI and embedding endpoints are only ever called over
    # the pinned TLS connection, which refuses http at use time; refuse it here
    # too, so the admin hears it on save rather than from a silent failure.
    if parsed.scheme.lower() != "https":
        raise ValueError(f"{field} must be an https URL")
    if not parsed.hostname:
        raise ValueError(f"{field} must name a host")
    reject_private_host(parsed.hostname, field=field)


def _check_public_hosts(changes: Mapping[str, Any]) -> None:
    """422 when an organization points AI, embeddings or SMTP at a private address.

    Blocking (DNS): called in a worker thread.
    """
    _check_public_url(changes.get("ai_base_url"), "AI base URL")
    _check_public_url(changes.get("search_embedding_base_url"), "Search embedding base URL")
    smtp_host = changes.get("smtp_host")
    if smtp_host:
        reject_private_host(str(smtp_host).strip(), field="SMTP host")


def _check_ceilings(changes: Mapping[str, Any], operator: ResolvedSettings) -> None:
    for field in CEILING_FIELDS:
        value = changes.get(field)
        if value is None:
            continue
        ceiling = int(operator.values[field])
        if int(value) > ceiling:
            raise HTTPException(
                status_code=422,
                detail=f"{field} may not exceed the operator's limit of {ceiling}.",
            )


def local_backend_allowed(scope: uuid.UUID | None) -> bool:
    """Return whether ``scope`` may use local disk photo storage.

    Allowed for operator scope and single-team instances; forbidden for hosted
    organizations because server disk is shared across tenants.
    """
    return scope is None or not tenancy.multi_tenant()


def touches_storage(changes: Mapping[str, Any]) -> bool:
    return not frozenset(STORAGE_ORG_FIELDS).isdisjoint(changes)


def _check_service_account(raw: str) -> None:
    """422 unless ``raw`` is a service-account key the GCS client can load.

    Parsed and loaded offline (no network): the message never echoes the key.
    """
    try:
        info = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail="GCS credentials must be a service-account JSON key file."
        ) from exc
    if not isinstance(info, dict) or any(not info.get(k) for k in _REQUIRED_CREDENTIAL_KEYS):
        raise HTTPException(
            status_code=422,
            detail="GCS credentials must be a service-account JSON key "
            "(with type, client_email and private_key).",
        )
    if info.get("type") != "service_account":
        raise HTTPException(
            status_code=422, detail="GCS credentials must be a service-account key."
        )
    # Pin ``token_uri`` to Google because google-auth POSTs to it on refresh.
    if info.get("token_uri") not in (None, "", GOOGLE_TOKEN_URI):
        raise HTTPException(
            status_code=422,
            detail=f"The service-account key's token_uri must be {GOOGLE_TOKEN_URI}.",
        )
    try:
        pinned = pinned_service_account_info(info)
    except UnsafeServiceAccount as exc:
        raise HTTPException(
            status_code=422,
            detail=f"The service-account key's universe_domain must be {GOOGLE_UNIVERSE_DOMAIN}.",
        ) from exc
    try:
        from google.oauth2 import service_account

        service_account.Credentials.from_service_account_info(pinned)  # type: ignore[no-untyped-call]
    except ImportError:  # pragma: no cover - google-cloud-storage is a dependency
        return
    except Exception as exc:  # never echo the key back
        raise HTTPException(
            status_code=422, detail="The GCS service-account key could not be loaded."
        ) from exc


def _check_allowed_mime(changes: Mapping[str, Any], operator: ResolvedSettings) -> None:
    """An organization's content types must all be on the operator's allow-list."""
    if changes.get("photo_allowed_mime") is None:
        return
    wanted = split_list(changes["photo_allowed_mime"])
    if not wanted:
        raise HTTPException(
            status_code=422, detail="List at least one content type, or clear the field."
        )
    # On its own, not only through the operator's list: an operator override
    # stored in the database is not re-validated when it is read.
    unsafe = refused_photo_mime(wanted)
    if unsafe:
        raise HTTPException(
            status_code=422,
            detail="Only raster image types can be allowed (no SVG, HTML or non-image "
            "types): " + ", ".join(unsafe),
        )
    allowed = set(split_list(operator.values["photo_allowed_mime"]))
    refused = [item for item in wanted if item not in allowed]
    if refused:
        raise HTTPException(
            status_code=422,
            detail="Not allowed by the operator: "
            + ", ".join(refused)
            + ". Allowed: "
            + ", ".join(sorted(allowed)),
        )


async def _check_storage(
    session: AsyncSession, scope: uuid.UUID, changes: Mapping[str, Any]
) -> None:
    """The storage an organization would run with after this save must be usable.

    Its own storage group is a GCS bucket with a service-account JSON of its
    own — never the server's credentials — or, self-hosted only, the local
    backend. A save that leaves the group inherited is not checked here.
    """
    prospective = app_settings_core.apply_org_override_changes(
        await app_settings_core.get_org_overrides(session, scope), changes
    )
    if not any(field in prospective for field in STORAGE_GROUP):
        return
    if changes.get("gcs_photo_credentials_json"):
        _check_service_account(str(changes["gcs_photo_credentials_json"]))
    resolved = app_settings_sources.resolve_settings(
        await app_settings_core.get_service_overrides(session), prospective, org_scope=scope
    )
    values = resolved.values
    backend = str(values["photo_storage_backend"]).lower().strip()
    if backend == "local":
        if not local_backend_allowed(scope):
            raise HTTPException(status_code=422, detail=HOSTED_LOCAL_STORAGE_REFUSED)
        return
    if backend != "gcs":
        raise HTTPException(
            status_code=422, detail="Photo storage backend must be 'gcs' or 'local'."
        )
    bucket = str(values["gcs_photo_bucket"]).strip()
    if not _BUCKET_NAME.fullmatch(bucket):
        raise HTTPException(
            status_code=422, detail="Set this organization's GCS bucket (a valid bucket name)."
        )
    if not values["gcs_photo_credentials_json"]:
        raise HTTPException(
            status_code=422,
            detail="A GCS bucket of this organization's needs its own service-account JSON: "
            "the platform's credentials are never used on it.",
        )


async def validate_org_changes(
    session: AsyncSession, scope: uuid.UUID, changes: Mapping[str, Any]
) -> None:
    """Run save-time validation for an organization scope (not the operator alias).

    Hosts must be public in every deployment mode, because every organization scope
    is a tenant. AI and embedding endpoints must also be https. Ceilings, MIME
    allow-lists, storage and embedding dimensions are checked too.
    """
    operator = app_settings_sources.resolve_settings(
        await app_settings_core.get_service_overrides(session), None
    )
    # Refuses a stored secret moving to a new origin, before anything is written
    # or any endpoint is called.
    app_settings_core.apply_org_override_changes(
        await app_settings_core.get_org_overrides(session, scope), changes
    )
    _check_ceilings(changes, operator)
    _check_allowed_mime(changes, operator)
    if touches_storage(changes):
        await _check_storage(session, scope, changes)
    try:
        await asyncio.to_thread(_check_public_hosts, changes)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not frozenset(EMBEDDING_FIELDS).isdisjoint(changes):
        await _check_embedding_dimensions(session, scope, changes)


async def _check_embedding_dimensions(
    session: AsyncSession, scope: uuid.UUID, changes: Mapping[str, Any]
) -> None:
    """Raise 422 if the prospective embedding config cannot produce index-width vectors.

    Probes an org's own endpoint against ``search_embedding_dimensions`` when
    embeddings are enabled so misconfigured models do not fail every document.
    Inherited endpoints are not probed, but enabling requires ``can_embed``.
    """
    prospective = app_settings_core.apply_org_override_changes(
        await app_settings_core.get_org_overrides(session, scope), changes
    )
    resolved = app_settings_sources.resolve_settings(
        await app_settings_core.get_service_overrides(session), prospective, org_scope=scope
    )
    config = app_settings_ai.ai_config_for(resolved)
    if not config.search_embeddings_enabled:
        return
    if not any(field in prospective for field in EMBEDDING_GROUP):
        if not embedding_service.can_embed(config):
            raise HTTPException(
                status_code=422,
                detail=(
                    "Semantic search cannot be switched on with the inherited embedding "
                    "settings (no API key or an unsupported provider): set this "
                    "organization's own endpoint, model and key."
                ),
            )
        return
    # End the read transaction: no connection is held open across the probe.
    await session.commit()
    problem = await asyncio.to_thread(embedding_service.probe_embedding_dimensions, config)
    if problem is not None:
        raise HTTPException(status_code=422, detail=problem)


async def embedding_identity(session: AsyncSession, org_id: uuid.UUID) -> tuple[bool, str]:
    """Whether an organization's semantic search is on, and in which vector space."""
    config = await app_settings_service.get_embedding_config(session, org_id=org_id)
    return config.search_embeddings_enabled, embedding_service.embedding_provenance(config)


async def enqueue_org_search_reindex(org_id: uuid.UUID) -> bool:
    """Queue the reindex of ONE organization's projects; never raises."""
    try:
        await enqueue_now(REINDEX_ORG_SEARCH_DOCUMENTS, str(org_id))
    except Exception:
        logger.exception("Failed to queue the search reindex of organization %s", org_id)
        return False
    return True


async def reindex_if_embeddings_moved(
    session: AsyncSession, org_id: uuid.UUID, before: tuple[bool, str] | None
) -> bool:
    """Enqueue ``org_id``'s reindex when its embedding identity differs from ``before``.

    ``before`` is ``None`` when the save did not touch an embedding field.
    """
    if before is None:
        return False
    if await embedding_identity(session, org_id) == before:
        return False
    return await enqueue_org_search_reindex(org_id)


def touches_embeddings(changes: Mapping[str, Any]) -> bool:
    return not frozenset(EMBEDDING_FIELDS).isdisjoint(changes)


async def write_org_changes(
    session: AsyncSession,
    org_id: uuid.UUID,
    changes: dict[str, Any],
    *,
    is_platform_admin: bool,
) -> uuid.UUID | None:
    """Save ``ORG_FIELDS`` changes for ``org_id`` and return the written scope.

    ``None`` means the operator document (self-hosted default org). There, credential
    groups and photo ceilings require a platform admin. The embedding endpoint and the
    GCS key raise 422, because the operator sets them in the server's environment.
    Enqueues an org search reindex if embedding identity changed.
    """
    unknown = sorted(set(changes) - ORG_FIELDS)
    if unknown:
        raise HTTPException(
            status_code=422,
            detail="Not an organization setting: " + ", ".join(unknown),
        )
    scope = app_settings_core.settings_scope_for(org_id)
    before = await embedding_identity(session, org_id) if touches_embeddings(changes) else None
    if scope is None:
        if "search_embedding_base_url" in changes:
            raise HTTPException(status_code=422, detail=OPERATOR_EMBEDDING_URL_READ_ONLY)
        if "gcs_photo_credentials_json" in changes:
            raise HTTPException(status_code=422, detail=OPERATOR_GCS_CREDENTIALS_READ_ONLY)
        require_operator_credential_writer(changes, is_platform_admin=is_platform_admin)
        await app_settings_service.update_service_overrides(session, changes)
    else:
        await validate_org_changes(session, scope, changes)
        await app_settings_service.update_org_overrides(session, scope, changes)
    await reindex_if_embeddings_moved(session, org_id, before)
    if scope is not None and touches_storage(changes):
        await note_storage_for_csp(session, org_id)
    return scope


async def note_storage_for_csp(session: AsyncSession, org_id: uuid.UUID) -> None:
    """Tell this process's CSP whether the organization's photos now come from GCS."""
    slug = await session.scalar(select(Organization.slug).where(Organization.id == org_id))
    policy = await policy_for_org(session, org_id)
    backend = policy.storage.backend if policy.storage.owner_org_id is not None else ""
    org_storage_csp.note_org_backend(
        org_id,
        str(slug or ""),
        backend,
        has_gcs_photos=await org_storage_csp.org_has_gcs_photos(session, org_id),
    )


def audit_scope_payload(changed: list[str], scope: uuid.UUID | None) -> dict[str, Any]:
    """The ``settings.update`` audit payload: what changed, and in which scope."""
    if scope is None:
        return {"changed_fields": changed, "scope": "platform"}
    return {"changed_fields": changed, "scope": "organization", "organization_id": str(scope)}
