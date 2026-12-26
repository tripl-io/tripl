"""Main-branch lookup, branch-id resolution and consistent-read isolation."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.plan_branch import BranchKind, BranchStatus, PlanBranch

if TYPE_CHECKING:
    from sqlalchemy.engine.interfaces import IsolationLevel

MAIN_BRANCH_NAME = "main"

# Snapshot isolation per dialect so every read in a transaction sees one state.
# PostgreSQL defaults to READ COMMITTED, where each statement sees a new state.
# SQLite is omitted because SQLAlchemy lacks REPEATABLE READ for it and tests
# run on a single connection with no concurrent writers.
_CONSISTENT_READ_ISOLATION: dict[str, IsolationLevel] = {"postgresql": "REPEATABLE READ"}


async def ensure_main_branch_id(session: AsyncSession, project_id: uuid.UUID) -> uuid.UUID:
    """Return the project's main branch id, creating it lazily on first use.

    Flushes without committing so the new row joins the caller's transaction.
    """
    existing = await session.scalar(
        select(PlanBranch.id).where(
            PlanBranch.project_id == project_id,
            PlanBranch.kind == BranchKind.main.value,
        )
    )
    if existing is not None:
        return existing
    branch = PlanBranch(
        project_id=project_id,
        name=MAIN_BRANCH_NAME,
        kind=BranchKind.main.value,
        status=BranchStatus.merged.value,
    )
    session.add(branch)
    await session.flush()
    return branch.id


async def resolve_branch_id(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id_override: uuid.UUID | None = None,
) -> uuid.UUID:
    """Resolve the target branch id for a service call (``None`` means main).

    Re-checks ``branch.project_id == project_id`` (404 on mismatch) so non-HTTP
    callers cannot cross project boundaries.
    """
    if branch_id_override is None:
        return await ensure_main_branch_id(session, project_id)
    branch = await session.get(PlanBranch, branch_id_override)
    if branch is None or branch.project_id != project_id:
        raise HTTPException(status_code=404, detail="Branch not found")
    return branch.id


async def _begin_consistent_read(session: AsyncSession) -> None:
    """Start a transaction on ``session`` at the dialect's consistent-read isolation level.

    Must be called on a fresh session before any statement starts a transaction
    (the request session is already open from auth). SQLAlchemy resets the
    isolation level when the connection returns to the pool.
    """
    level = _CONSISTENT_READ_ISOLATION.get(session.get_bind().dialect.name)
    if level is not None:
        await session.connection(execution_options={"isolation_level": level})
