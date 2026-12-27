"""Lazy recording of expired read-only platform step-ins.

Explicit ends and superseding step-ins record ``platform.step_in_end`` directly.
Natural expiries are closed on first observation by org resolution or step-in
listing, setting ``ended_at = expires_at`` and auditing ``{"expired": true}`` in
the target organization. Uses a compare-and-set on ``ended_at IS NULL`` so
concurrent requests record each expiry at most once.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.organization import Organization
from tripl.models.platform_step_in import PlatformStepIn
from tripl.models.user import User
from tripl.services.audit import audit_service


async def close_expired_step_ins(
    session: AsyncSession, user: User, *, org_id: uuid.UUID | None = None
) -> int:
    """Close and audit ``user``'s expired, un-ended step-ins; return count closed.

    Call before loading :class:`PlatformStepIn` rows because the bulk update
    uses ``synchronize_session=False``. Commits only if at least one row closed.
    """
    now = datetime.now(UTC)
    statement = (
        select(
            PlatformStepIn.id,
            PlatformStepIn.organization_id,
            PlatformStepIn.expires_at,
            Organization.slug,
        )
        .join(Organization, Organization.id == PlatformStepIn.organization_id)
        .where(
            PlatformStepIn.user_id == user.id,
            PlatformStepIn.ended_at.is_(None),
            PlatformStepIn.expires_at <= now,
        )
        .order_by(PlatformStepIn.expires_at, PlatformStepIn.id)
    )
    if org_id is not None:
        statement = statement.where(PlatformStepIn.organization_id == org_id)
    rows = (await session.execute(statement)).all()
    closed = 0
    for step_in_id, organization_id, expires_at, slug in rows:
        result = await session.execute(
            update(PlatformStepIn)
            .where(PlatformStepIn.id == step_in_id, PlatformStepIn.ended_at.is_(None))
            .values(ended_at=expires_at)
            .execution_options(synchronize_session=False)
        )
        if getattr(result, "rowcount", 0) != 1:
            # Another request recorded it first.
            continue
        await audit_service.record(
            session,
            user=user,
            action="platform.step_in_end",
            target_type="organization",
            target_id=organization_id,
            target_name=slug,
            payload={"step_in_id": str(step_in_id), "expired": True},
            organization_id=organization_id,
            commit=False,
        )
        closed += 1
    if closed:
        await session.commit()
    return closed
