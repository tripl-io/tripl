"""Row locks on ``plan_branches`` that serialize plan writes (PostgreSQL only).

A plan write holds its branch row ``FOR SHARE`` until its transaction ends. A merge or an
update from main locks the working branch ``FOR UPDATE``, then main, before it reads either
plan, so no write lands between its conflict check and its apply step. Main's lock is
``FOR NO KEY UPDATE``: ``FOR UPDATE`` would block the foreign-key check (``FOR KEY SHARE``)
of every scan insert on main.

Deadlock rules:
* A plan write that changes a ``plan_branches`` row takes ``FOR UPDATE``, not ``FOR SHARE``:
  two ``FOR SHARE`` holders updating one row deadlock.
* Lock a working branch before main. A transfer locks its branches in id order, never main.
* A merge calls ``lock_variables_for_merge`` before it writes events, the order scans use.
  A scan inserting the same new row can still deadlock with it: see ``is_retryable``.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.id_chunks import chunked
from tripl.models.plan_branch import BranchKind, PlanBranch
from tripl.models.variable import Variable

__all__ = [
    "hold_branch_for_plan_write",
    "hold_branches_for_transfer",
    "hold_main_plan_for_write",
    "is_retryable",
    "lock_branch_for_update",
    "lock_main_plan_for_merge",
    "lock_variables_for_merge",
    "locks_rows",
]


# SQLSTATEs of a transaction the database aborted to break a cycle or an
# unserializable read: worth one more try, not a 500.
_RETRYABLE_SQLSTATES = frozenset({"40P01", "40001"})


def is_retryable(exc: DBAPIError) -> bool:
    """Whether the database aborted the transaction for a concurrent one's sake."""
    codes = (getattr(exc.orig, "sqlstate", None), getattr(exc.orig, "pgcode", None))
    return any(code in _RETRYABLE_SQLSTATES for code in codes)


def locks_rows(session: AsyncSession) -> bool:
    """Whether ``session`` talks to a database these row locks mean anything on."""
    return session.get_bind().dialect.name == "postgresql"


async def hold_branch_for_plan_write(
    session: AsyncSession, branch_id: uuid.UUID, *, working_only: bool = False
) -> PlanBranch | None:
    """Re-read ``branch_id`` holding ``FOR SHARE`` until transaction end.

    Uses ``populate_existing`` so callers see the post-wait committed status
    instead of a cached identity-map instance. When ``working_only`` is true,
    skips main and returns ``None`` without locking.
    """
    stmt = (
        select(PlanBranch)
        .where(PlanBranch.id == branch_id)
        .execution_options(populate_existing=True)
    )
    if working_only:
        stmt = stmt.where(PlanBranch.kind == BranchKind.working.value)
    if locks_rows(session):
        stmt = stmt.with_for_update(read=True)
    branch: PlanBranch | None = await session.scalar(stmt)
    return branch


async def hold_branches_for_transfer(
    session: AsyncSession, branch_ids: list[uuid.UUID]
) -> dict[uuid.UUID, PlanBranch]:
    """Re-read and lock ``branch_ids`` with ``FOR NO KEY UPDATE`` in ascending id order.

    Not ``FOR SHARE``: two opposite transfers would both hold it, then deadlock on the
    entity rows they write. Id order keeps transfers that share a branch from each
    holding a row the other wants. Returns the rows found, as committed after the wait.
    """
    found: dict[uuid.UUID, PlanBranch] = {}
    for branch_id in sorted(set(branch_ids)):
        stmt = (
            select(PlanBranch)
            .where(PlanBranch.id == branch_id)
            .execution_options(populate_existing=True)
        )
        if locks_rows(session):
            stmt = stmt.with_for_update(key_share=True)
        branch = await session.scalar(stmt)
        if branch is not None:
            found[branch_id] = branch
    return found


async def hold_main_plan_for_write(session: AsyncSession, project_id: uuid.UUID) -> None:
    """Hold the project's main branch row ``FOR SHARE`` during a write to main.

    Serializes main edits against merges so a write cannot land between a
    merge's conflict check and its apply step. Keyed by resolved ``project_id``
    because slugs are only unique within an organization. No-op off PostgreSQL.
    """
    if not locks_rows(session):
        return
    await session.execute(
        select(PlanBranch.id)
        .where(PlanBranch.project_id == project_id, PlanBranch.kind == BranchKind.main.value)
        .with_for_update(read=True, of=PlanBranch)
    )


async def lock_branch_for_update(
    session: AsyncSession, project_id: uuid.UUID, branch_id: uuid.UUID
) -> PlanBranch:
    """Load ``branch_id`` ``FOR UPDATE`` for status-checked branch mutations; 404 if absent.

    Uses ``populate_existing`` so a waiter reads the status committed by a
    concurrent merge, update or transition instead of a stale cached instance.
    """
    branch: PlanBranch | None = await session.scalar(
        select(PlanBranch)
        .where(PlanBranch.id == branch_id, PlanBranch.project_id == project_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if branch is None:
        raise HTTPException(status_code=404, detail="Branch not found")
    return branch


async def lock_main_plan_for_merge(session: AsyncSession, main_branch_id: uuid.UUID) -> None:
    """Hold main's branch row against plan writes until the merge commits.

    Taken after the merged branch's own row, before main is read for the
    conflict check, and held through ``_apply_merge``. See the
    module docstring for why ``NO KEY UPDATE``.
    """
    if not locks_rows(session):
        return
    await session.execute(
        select(PlanBranch.id).where(PlanBranch.id == main_branch_id).with_for_update(key_share=True)
    )


async def lock_variables_for_merge(
    session: AsyncSession, variable_ids: Collection[uuid.UUID], *, moves_keys: bool
) -> None:
    """Lock main variables a merge writes in id order before writing main events.

    Pass ``moves_keys=True`` when any variable is deleted, renamed or changes
    ``source_name`` so PostgreSQL takes ``FOR UPDATE`` upfront instead of
    upgrading later while event locks are held.
    """
    if not variable_ids or not locks_rows(session):
        return
    for chunk in chunked(sorted(variable_ids)):
        await session.execute(
            select(Variable.id)
            .where(Variable.id.in_(chunk))
            .order_by(Variable.id)
            .with_for_update(key_share=not moves_keys)
        )
