from __future__ import annotations

import enum
import json
import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Final, Literal, cast

from sqlalchemy import ColumnElement, desc, func, null, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import extensions
from tripl.context import current_branch
from tripl.models.audit_log import AuditLog
from tripl.models.project import Project
from tripl.models.user import User
from tripl.schemas.audit import (
    AuditEntryDetailResponse,
    AuditEntryResponse,
    AuditListResponse,
)
from tripl.services.projects.project_lookup import owning_org_id, project_slug_clause

# Fields that must never make it into the audit payload — credentials, hashes,
# anything you would not want to read back from the audit UI in cleartext.
# Matching is exact-key (no substring); the alerting destination secrets below
# don't fit the generic password/token/secret names, so they're listed by name.
_REDACTED_KEYS = frozenset(
    {
        "password",
        "password_encrypted",
        "password_hash",
        "secret",
        "token",
        "credentials",
        # Alerting destination secrets (AlertDestinationCreate).
        "webhook_url",
        "bot_token",
        "target_url",
        "webhook_header_value",
        "jira_api_token",
        "linear_api_key",
        "pagerduty_routing_key",
        "teams_webhook_url",
    }
)

# ``audit_log.target_name`` is ``String(255)`` while ``Event.name`` is
# ``String(500)``. Truncate centrally here so long event names cannot fail the
# audit INSERT after the write itself has already committed.
_TARGET_NAME_MAX = 255


class BoundOrg(enum.Enum):
    """Sentinel type of :data:`BOUND_ORG`."""

    token = 0


#: ``record(organization_id=...)``'s default: the project's organization, else
#: the bound one. Pass an id to file the row elsewhere (a new organization's
#: ``org.create``), or ``None`` for a platform-scope row (``org.delete_complete``).
BOUND_ORG: Final = BoundOrg.token


def _jsonable(payload: dict[str, Any]) -> dict[str, Any]:
    """Round-trip through JSON to coerce UUIDs, datetimes, enums to primitives."""
    return cast(dict[str, Any], json.loads(json.dumps(payload, default=str)))


def _redact(payload: dict[str, Any]) -> dict[str, Any]:
    return {k: ("***" if k in _REDACTED_KEYS else v) for k, v in payload.items()}


#: How many ids and names one bulk row carries: the payload is an uncapped JSON
#: column, and a bulk request may list any number of targets.
_BULK_SAMPLE = 200


def bulk_payload(
    noun: str,
    ids: Sequence[uuid.UUID],
    names: Sequence[str] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the single audit payload for a bulk request.

    Pass every ID actually touched, without duplicates, not the raw request list:
    ``count`` is the true number of targets, while the ID and name lists are samples
    of at most ``_BULK_SAMPLE``. Deletes must also pass ``names`` because the deleted
    rows no longer exist. Fixed keys override ``extra``.
    """
    return {
        **(extra or {}),
        "count": len(ids),
        f"{noun}_ids": [str(target_id) for target_id in ids[:_BULK_SAMPLE]],
        "truncated": len(ids) > _BULK_SAMPLE,
        **({} if names is None else {f"{noun}_names": list(names[:_BULK_SAMPLE])}),
    }


async def record(
    session: AsyncSession,
    *,
    user: User | None,
    action: str,
    target_type: str,
    target_id: uuid.UUID | None,
    target_name: str = "",
    project: Project | None = None,
    project_slug: str | None = None,
    payload: dict[str, Any] | None = None,
    commit: bool = True,
    organization_id: uuid.UUID | None | Literal[BoundOrg.token] = BOUND_ORG,
) -> AuditLog:
    """Write one audit row, truncating ``target_name`` and masking secret payload keys.

    Only top-level keys in ``_REDACTED_KEYS`` are masked: a nested secret must be a
    ``SecretStr`` or be removed by the caller.
    ``commit=True`` serves single-row callers; batch callers pass ``commit=False``
    and commit once for atomicity. Branch comes from ``current_branch()`` (empty
    does not imply ``main``); pass ``organization_id=None`` for platform scope.
    """
    project_id: uuid.UUID | None
    slug = ""
    # The row belongs to the project's organization, else the bound one (the
    # default when none is bound), so the feed can be read per organization.
    owning_org = owning_org_id()
    if project is not None:
        project_id = project.id
        slug = project.slug
        owning_org = project.organization_id
    elif project_slug:
        row = (
            await session.execute(
                select(Project.id, Project.slug, Project.organization_id).where(
                    project_slug_clause(project_slug)
                )
            )
        ).one_or_none()
        if row is None:
            project_id = None
            slug = project_slug
        else:
            project_id, slug, owning_org = row
    else:
        project_id = None
    org_id: uuid.UUID | None = owning_org if organization_id is BOUND_ORG else organization_id

    # Read once per row so a ``commit=False`` batch (the inbox bulk route) is
    # consistent within itself; that route carries no branch, so it gets NULL.
    branch = current_branch()

    entry = AuditLog(
        user_id=user.id if user else None,
        user_email=user.email if user else "",
        project_id=project_id,
        project_slug=slug,
        organization_id=org_id,
        branch_id=branch[0] if branch else None,
        branch_name=branch[1] if branch else "",
        action=action,
        target_type=target_type,
        target_id=target_id,
        target_name=(target_name or "")[:_TARGET_NAME_MAX],
        payload=_redact(_jsonable(payload or {})),
    )
    if org_id is None:
        # A platform-scope row. ``None`` alone would let the column's default
        # (the default organization) fill it in; ``NULL`` is written as such.
        entry.organization_id = null()
    session.add(entry)
    if org_id is not None:
        # Audit sinks (the organization's audit webhook), in this very
        # transaction: the row is delivered if and only if it commits.
        await extensions.on_audit_recorded(session, entry, org_id)
    if commit:
        await session.commit()
    return entry


async def _project_scope(session: AsyncSession, project_slug: str) -> ColumnElement[bool]:
    """Build a predicate matching ``project_slug`` in the bound organization.

    Matches resolved ``Project.id`` when live so renames or reused slugs never
    split or leak history. Falls back to denormalized ``project_slug`` only
    when deleted (including ``project.delete``); callers must filter by org.
    """
    owner_id: uuid.UUID | None = await session.scalar(
        select(Project.id).where(project_slug_clause(project_slug))
    )
    return (
        AuditLog.project_id == owner_id
        if owner_id is not None
        else AuditLog.project_slug == project_slug
    )


async def list_entries(
    session: AsyncSession,
    *,
    project_slug: str | None = None,
    action: str | None = None,
    user_id: uuid.UUID | None = None,
    user_email: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> AuditListResponse:
    # Restrict to the bound organization so one tenant never reads another's
    # audit payloads (warehouse details, scan SQL).
    conditions = [AuditLog.organization_id == owning_org_id()]
    if project_slug:
        conditions.append(await _project_scope(session, project_slug))
    if action:
        conditions.append(AuditLog.action == action)
    if user_id:
        conditions.append(AuditLog.user_id == user_id)
    if user_email:
        conditions.append(func.lower(AuditLog.user_email).like(f"%{user_email.lower()}%"))
    if since:
        conditions.append(AuditLog.created_at >= since)
    if until:
        conditions.append(AuditLog.created_at < until)

    # ``created_at`` uses Postgres ``transaction_timestamp()``, so rows written
    # in one batch share an identical timestamp. Append ``AuditLog.id`` so
    # ``LIMIT``/``OFFSET`` pagination has a deterministic total order.
    rows = (
        (
            await session.execute(
                select(AuditLog)
                .where(*conditions)
                .order_by(desc(AuditLog.created_at), desc(AuditLog.id))
                .limit(limit)
                .offset(offset)
            )
        )
        .scalars()
        .all()
    )
    total = int(
        await session.scalar(select(func.count()).select_from(AuditLog).where(*conditions)) or 0
    )
    return AuditListResponse(
        items=[AuditEntryResponse.model_validate(r) for r in rows],
        total=total,
    )


async def get_entry(
    session: AsyncSession, entry_id: uuid.UUID, *, project_slug: str | None = None
) -> AuditEntryDetailResponse | None:
    """Return one audit entry with its payload, or ``None`` if absent or outside scope.

    Entries of another organization, and with ``project_slug`` those of another
    project or of none, return ``None`` so callers answer 404 without leaking existence.
    """
    query = select(AuditLog).where(
        AuditLog.id == entry_id, AuditLog.organization_id == owning_org_id()
    )
    if project_slug:
        query = query.where(await _project_scope(session, project_slug))
    row = await session.scalar(query)
    return AuditEntryDetailResponse.model_validate(row) if row is not None else None
