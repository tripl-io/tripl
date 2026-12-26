"""Row locks on ``plan_branches`` that serialise plan writes against a merge.

One mechanism for three merge-time races: the
``plan_branches`` row of the branch a write lands on is the lock for that
branch's plan.

* A plan write takes its branch's row ``FOR SHARE`` in the request's own
  transaction and holds it until that transaction ends. Writes to one branch
  share the lock, so they never wait for each other.
* A merge takes the merged branch's row ``FOR UPDATE``
  (:func:`lock_branch_for_update`) and MAIN's row ``FOR NO KEY UPDATE``
  (:func:`lock_main_plan_for_merge`) before it reads main for the conflict
  check, holding both to its commit.

``FOR SHARE`` conflicts with both of the merge's locks, so every plan write is
ordered wholly before or wholly after a merge of its branch or into main: a
write that arrives mid-merge waits for the merge to commit and then re-reads the
row (PostgreSQL returns the newest committed version to a locking read at READ
COMMITTED), sees ``merged`` and is refused — or, on main, applies on top of the
merged plan; a merge that arrives mid-write waits for the write to commit and
then snapshots a plan that includes it.

Why main's lock is ``FOR NO KEY UPDATE`` and not ``FOR UPDATE``: every insert of
a main-scoped row (an event, a type, a variable) takes ``FOR KEY SHARE`` on
main's row for its foreign key, and that is compatible with ``NO KEY UPDATE``
but not with ``UPDATE``. So a scan inserting events on main in a worker is not
queued behind a merge it has nothing to do with; only the writes that took the
explicit ``FOR SHARE`` are.

DEADLOCK AUDIT. Two ``FOR SHARE`` holders that both go on to
UPDATE the same row deadlock. No write path that takes this lock updates the
``plan_branches`` row: the rows it is written from are the transition route
(status), the merge (status, ``merged_*``) and branch deletion, and none of
them resolves its branch through ``?branch=``, the comment path or the photo
path. The merge and the transition route take ``FOR UPDATE`` up front rather
than ``FOR SHARE`` and upgrading, so a transition decides on the status a merge
in flight leaves behind. Anything new that wants to change a branch row inside
a plan write must take ``FOR UPDATE`` there instead.

Lock order: a merge locks its branch, then main. A plan write takes exactly one
of these rows. A write that held main's row and then needed a WORKING branch's
row for a foreign key while a merge of that branch waited on main would
deadlock. No plan write found in the audit inserts rows pointing at a branch
other than its own, and PostgreSQL would abort one side with 40P01 rather than
hang if one ever did.

Moving or copying changes between branches (``plan_branch_transfer_service``)
is the one plan write that holds TWO branch rows. It takes both ``FOR NO KEY
UPDATE`` (:func:`hold_branches_for_transfer`), in ascending id order, and
updates neither. Not ``FOR SHARE`` like an ordinary write: two transfers in
opposite directions (A→B and B→A) would both get their shared locks, then each
write the target's entity rows and revert the source's, in opposite order,
and deadlock on those rows. ``NO KEY UPDATE`` conflicts with itself, so
transfers touching a common branch run one after the other; it conflicts with
``FOR SHARE`` too, so an ordinary write to either branch waits for the
transfer (or the transfer for it), and it does not conflict with the ``FOR KEY
SHARE`` its own inserts take. A merge takes ``FOR UPDATE`` on its own branch,
then main, and never a second working branch; a transfer never locks main.
So no cycle exists: the transfer holds only working-branch rows, taken in a
fixed order, and waits for nothing else while holding them. Anything new that
takes a working branch's row while holding another one must take them in the
same order.

A scan takes none of these rows, so the merge meets it on the plan's own rows.
In one transaction a collection first updates main's variables, then writes
events and their values. A merge deletes and rewrites events before variables,
so it takes the rows of the variables it is about to write first
(:func:`lock_variables_for_merge`), and waits for a scan while holding no event.
A scan that inserts the very variable or event a merge creates can still close a
cycle on the unique index; the merge answers that with a 409 to try again
(:func:`is_retryable`).

PostgreSQL only: SQLite (the unit suite) has one writer at a time and no row
locks, so the lock clause is left off there. The row is still read afresh, so
callers see the same row either way.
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
    """Re-read the branch row, holding it ``FOR SHARE`` to the end of the transaction.

    Returns the row as it stands once the lock is granted — after any merge that
    held it has committed — so the caller decides on the current status, not on
    one read before the wait. ``populate_existing`` for the same reason
    ``lock_branch_for_update`` uses it: an instance already in the identity map
    would otherwise hand back the pre-wait status.

    ``working_only`` skips main (returns ``None`` for it, locking nothing): the
    comment path locks only a working branch, since only a working branch's
    threads move in a merge.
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
    """Re-read the branch rows a transfer touches, each ``FOR NO KEY UPDATE``.

    One at a time in ascending id order, so two transfers sharing a branch
    queue on the same first row instead of each holding one the other wants
    (see the DEADLOCK AUDIT above). Returns the rows found, keyed by id, as
    they stand once every lock is granted.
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
    """Hold the project's main branch row ``FOR SHARE`` for a write to main.

    The main-side half of the merge-race fix: a main edit either commits before a
    merge reads main for its conflict check, or waits until the merge has
    committed and then applies on top of it. It never lands in between, where the
    merge's apply step would overwrite it without reporting a conflict.

    A no-op off PostgreSQL, where it would only cost a query per write. A
    project whose main row does not exist yet has no branch that could be
    merging into it, so there is nothing to wait for.

    Keyed by the project's id, which the caller resolved within its
    organization (F20 PR3): a slug is unique only inside an organization.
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
    """Load the branch row ``FOR UPDATE``, to the end of the transaction; 404 if absent.

    For whoever decides on the branch's status and then writes the row: merge,
    update from main, and status transition. A second one blocks until the first
    commits and then reads the status it left, so its own status check refuses.

    ``populate_existing`` because an instance already in the identity map would
    otherwise hand back the status read before the wait.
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
    """Hold main's variables a merge writes, before it writes any of main's events.

    ``moves_keys``: one of them is deleted, renamed or given another scan
    identity. PostgreSQL then needs the full row lock, and a weaker one taken
    here would be raised later, with events held. One mode for all of them,
    because a second statement would break the id order.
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
