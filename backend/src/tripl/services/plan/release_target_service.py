"""Set the app version a plan branch ships in.

The one write a MERGED branch still takes: releases slip, so the target version
must stay editable after the merge. It changes no plan row, so the plan hash,
approvals and the merge record are untouched. A closed branch is shelved, so it
takes nothing until it is reopened; main has no target version.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.plan_branch import BranchKind, BranchStatus, PlanBranch
from tripl.schemas.release import BranchTargetVersionResponse
from tripl.services.metrics import release_scorecard_service
from tripl.services.projects.project_lookup import resolve_project_id

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
MAX_LENGTH = 500


@dataclass(frozen=True)
class TargetVersionChange:
    """The saved change. The caller audits it, then runs ``describe_target_version``."""

    branch_id: uuid.UUID
    target_version: str | None
    branch_name: str
    previous: str | None
    after_merge: bool

    @property
    def changed(self) -> bool:
        return self.previous != self.target_version


def normalize_target_version(value: str | None) -> str | None:
    """Stripped text, or None for blank. Control characters and long values are 422."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if _CONTROL_RE.search(text):
        raise HTTPException(
            status_code=422, detail="The version must not contain control characters"
        )
    if len(text) > MAX_LENGTH:
        raise HTTPException(
            status_code=422, detail=f"The version is at most {MAX_LENGTH} characters"
        )
    return text


async def set_target_version(
    session: AsyncSession, slug: str, branch_id: uuid.UUID, value: str | None
) -> TargetVersionChange:
    project_id = await resolve_project_id(session, slug)
    # Validate before taking the row lock.
    normalized = normalize_target_version(value)
    branch = await session.scalar(
        select(PlanBranch)
        .where(PlanBranch.id == branch_id, PlanBranch.project_id == project_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if branch is None:
        raise HTTPException(status_code=404, detail="Branch not found")
    if branch.kind == BranchKind.main.value:
        raise HTTPException(status_code=400, detail="The main branch has no target version")
    if branch.status == BranchStatus.closed.value:
        raise HTTPException(status_code=409, detail="The branch is closed; reopen the branch first")
    previous = branch.target_version
    after_merge = branch.status == BranchStatus.merged.value
    name = branch.name
    if previous != normalized:
        branch.target_version = normalized
        await session.commit()
    else:
        await session.rollback()
    return TargetVersionChange(
        branch_id=branch_id,
        target_version=normalized,
        branch_name=name,
        previous=previous,
        after_merge=after_merge,
    )


async def describe_target_version(
    session: AsyncSession, slug: str, change: TargetVersionChange
) -> BranchTargetVersionResponse:
    """The response for a saved change, with the "never seen" warning (a heavier read)."""
    seen, warning = (True, None)
    if change.target_version is not None:
        project_id = await resolve_project_id(session, slug)
        seen, warning = await release_scorecard_service.check_target_version_seen(
            session, project_id, change.target_version
        )
    return BranchTargetVersionResponse(
        branch_id=change.branch_id,
        target_version=change.target_version,
        seen=seen,
        warning=warning,
    )
