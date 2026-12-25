"""Asks the installed extensions whether a write to the main plan may go ahead."""

import uuid

from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import extensions
from tripl.core.plan_policy import PlanPolicyContext, blocking, refusal_detail
from tripl.models.project import Project


async def refuse_a_blocked_main_write(
    session: AsyncSession, project_id: uuid.UUID, actor_id: uuid.UUID | None
) -> None:
    """409 ``policy_violations`` when a ``direct_edit`` policy blocks this main write.

    For a caller who has already passed the route's write gate, so one who may
    not write at all gets the gate's 403 and not an instruction to use a branch.
    """
    if not extensions.extensions():
        return
    project = (
        await session.execute(
            select(Project.organization_id, Project.slug).where(Project.id == project_id)
        )
    ).one()
    violations = blocking(
        await extensions.plan_policy_violations(
            session,
            PlanPolicyContext(
                phase="direct_edit",
                organization_id=project.organization_id,
                project_id=project_id,
                project_slug=project.slug,
                actor_id=actor_id,
            ),
        )
    )
    if not violations:
        return
    detail = refusal_detail(violations)
    raise extensions.GateRefused(
        detail["message"],
        extra={"policy_violations": detail["policy_violations"]},
        status_code=status.HTTP_409_CONFLICT,
    )
