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

# The isolation under which every read of one transaction sees ONE committed
# state, per dialect. Postgres needs it: its default READ
# COMMITTED gives each statement a fresh snapshot. SQLite, the test database, is
# deliberately absent. SQLAlchemy has no REPEATABLE READ for it, pysqlite does not
# honour its SERIALIZABLE for reads (it emits no BEGIN before a SELECT), and the
# suite runs every session on one connection, where no other writer can
# interleave.
_CONSISTENT_READ_ISOLATION: dict[str, IsolationLevel] = {"postgresql": "REPEATABLE READ"}


async def ensure_main_branch_id(session: AsyncSession, project_id: uuid.UUID) -> uuid.UUID:
    """Return the project's main branch id, creating it on first use.

    Resolved lazily (rather than only at project creation) so every code path —
    including projects seeded directly via the ORM in tests — gets a valid
    ``branch_id`` for the live plan. Flushes (not commits) so it joins the
    caller's transaction.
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
    """Resolve which branch a service call should act on.

    Service code passes the editor's optional override through (``None`` =
    operate on main). Defence in depth: even though the API dep already
    validates the override against the slug, the service re-checks ownership so
    non-HTTP callers (workers, tests) can't slip into the wrong project.
    """
    if branch_id_override is None:
        return await ensure_main_branch_id(session, project_id)
    branch = await session.get(PlanBranch, branch_id_override)
    if branch is None or branch.project_id != project_id:
        raise HTTPException(status_code=404, detail="Branch not found")
    return branch.id


async def _begin_consistent_read(session: AsyncSession) -> None:
    """Open ``session``'s transaction at the level whose reads share one state.

    Postgres fixes a transaction's isolation at its first statement, so the
    level has to ride on the BEGIN and ``session`` must not have started a
    transaction yet. The request session always has — the auth dependency read
    the user through it before any service ran — and SQLAlchemy refuses to raise
    the level in place, so callers pass a session of their own.
    SQLAlchemy restores the engine default when the connection goes back to the
    pool, so the level ends with this transaction.
    """
    level = _CONSISTENT_READ_ISOLATION.get(session.get_bind().dialect.name)
    if level is not None:
        await session.connection(execution_options={"isolation_level": level})
