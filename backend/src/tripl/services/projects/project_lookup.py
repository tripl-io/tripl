"""Organization-scoped project slug resolution.

Every slug lookup filters by :func:`tripl.context.require_org_id` and raises
:class:`~tripl.context.OrgContextMissing` when unbound. Do not compare
``Project.slug`` directly elsewhere (enforced by
``tests/test_project_slug_guard.py``); use :func:`project_slug_clause` in joins.
Imports models and org context only so any service can import it safely.
"""

from __future__ import annotations

import uuid

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.context import current_org_id, require_org_id
from tripl.models.organization import DEFAULT_ORG_ID
from tripl.models.project import Project

PROJECT_NOT_FOUND = "Project not found"


def owning_org_id() -> uuid.UUID:
    """Return the bound organization ID, or ``DEFAULT_ORG_ID`` for reads and audit.

    Do not use for creating tenant-owned rows (projects, data sources, API keys,
    invitations): those columns have no default and must call
    :func:`~tripl.context.require_org_id` so unbound writes fail closed.
    """
    return current_org_id() or DEFAULT_ORG_ID


async def project_slug_taken(
    session: AsyncSession,
    organization_id: uuid.UUID,
    slug: str,
    *,
    exclude_project_id: uuid.UUID | None = None,
) -> bool:
    """Return whether ``slug`` is already used by a project in ``organization_id``.

    Matches ``uq_projects_organization_slug`` (unique per organization). Pass
    ``exclude_project_id`` when renaming an existing project.
    """
    statement = select(Project.id).where(
        Project.organization_id == organization_id, Project.slug == slug
    )
    if exclude_project_id is not None:
        statement = statement.where(Project.id != exclude_project_id)
    return await session.scalar(statement.limit(1)) is not None


def project_slug_clause(slug: str) -> ColumnElement[bool]:
    """``Project`` is the project named ``slug`` in the bound organization."""
    return and_(Project.organization_id == require_org_id(), Project.slug == slug)


async def resolve_project(session: AsyncSession, slug: str) -> Project:
    """The bound organization's project ``slug``; 404 :data:`PROJECT_NOT_FOUND` when there is none.

    The detail never echoes the slug: an unknown project and one the caller may
    not see get the same answer from every route, so the 404 reveals nothing.
    """
    project: Project | None = await session.scalar(select(Project).where(project_slug_clause(slug)))
    if project is None:
        raise HTTPException(status_code=404, detail=PROJECT_NOT_FOUND)
    return project


async def resolve_project_id(session: AsyncSession, slug: str) -> uuid.UUID:
    """:func:`resolve_project` for callers that only need the id (one narrow select)."""
    project_id: uuid.UUID | None = await session.scalar(
        select(Project.id).where(project_slug_clause(slug))
    )
    if project_id is None:
        raise HTTPException(status_code=404, detail=PROJECT_NOT_FOUND)
    return project_id
