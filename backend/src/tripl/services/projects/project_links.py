"""Organization-qualified project URLs (``/o/{org_slug}/p/{project_slug}/...``).

Project slugs are unique only within an organization, so server-emitted links
always include the organization slug (which is immutable).
- :func:`project_url` builds relative or absolute (with ``base_url``) links.
- :func:`qualify_project_path` upgrades stored org-less ``/p/{slug}/...`` paths
  at read time (search documents keep org-less ``route_path`` in ``content_hash``
  so hashes stay org-independent).
- Slug lookup helpers resolve org/project slugs by project ID for workers.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tripl.models.organization import Organization
from tripl.models.project import Project

__all__ = [
    "legacy_project_path",
    "project_link",
    "project_link_slugs",
    "project_link_slugs_sync",
    "project_org_slugs",
    "project_org_slugs_sync",
    "project_url",
    "qualify_project_path",
]

_LEGACY_PREFIX = "/p/"


def project_url(org_slug: str, project_slug: str, path: str = "", *, base_url: str = "") -> str:
    """Build ``{base_url}/o/{org_slug}/p/{project_slug}{path}``.

    Omitting ``base_url`` returns a relative path (API and notifications);
    passing it returns an absolute URL for external messages.
    """
    if path and not path.startswith(("/", "?")):
        path = f"/{path}"
    return f"{base_url.rstrip('/')}/o/{org_slug}/p/{project_slug}{path}"


def legacy_project_path(project_slug: str, path: str = "") -> str:
    """The org-less ``/p/{project_slug}{path}`` form.

    Only for text whose hash must not depend on the organization (search
    documents' ``route_path``); qualify it with :func:`qualify_project_path`
    before it leaves the server.
    """
    if path and not path.startswith(("/", "?")):
        path = f"/{path}"
    return f"{_LEGACY_PREFIX}{project_slug}{path}"


def qualify_project_path(org_slug: str, path: str) -> str:
    """Prefix ``/p/{slug}/...`` with ``/o/{org_slug}``; return other paths unchanged.

    Idempotent for already qualified paths, absolute URLs, and empty strings.
    """
    if path.startswith(_LEGACY_PREFIX):
        return f"/o/{org_slug}{path}"
    return path


def _slugs_stmt(project_ids: Iterable[uuid.UUID]) -> Select[uuid.UUID, str, str]:
    return (
        select(Project.id, Organization.slug, Project.slug)
        .join(Organization, Organization.id == Project.organization_id)
        .where(Project.id.in_(set(project_ids)))
    )


async def project_link_slugs(
    session: AsyncSession, project_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, tuple[str, str]]:
    """Map each ``project_id`` to ``(org_slug, project_slug)``."""
    ids = set(project_ids)
    if not ids:
        return {}
    rows = (await session.execute(_slugs_stmt(ids))).all()
    return {project_id: (org_slug, slug) for project_id, org_slug, slug in rows}


def project_link_slugs_sync(
    session: Session, project_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, tuple[str, str]]:
    """The sync twin of :func:`project_link_slugs`, for worker tasks."""
    ids = set(project_ids)
    if not ids:
        return {}
    rows = session.execute(_slugs_stmt(ids)).all()
    return {project_id: (org_slug, slug) for project_id, org_slug, slug in rows}


async def project_org_slugs(
    session: AsyncSession, project_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """Map each ``project_id`` to its ``org_slug``."""
    return {
        project_id: org_slug
        for project_id, (org_slug, _slug) in (
            await project_link_slugs(session, project_ids)
        ).items()
    }


def project_org_slugs_sync(
    session: Session, project_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """The sync twin of :func:`project_org_slugs`."""
    return {
        project_id: org_slug
        for project_id, (org_slug, _slug) in project_link_slugs_sync(session, project_ids).items()
    }


async def project_link(session: AsyncSession, project_id: uuid.UUID, path: str = "") -> str:
    """The relative org-qualified link to ``path`` in the project with this id.

    Raises ``LookupError`` for a project that does not exist.
    """
    slugs = (await project_link_slugs(session, [project_id])).get(project_id)
    if slugs is None:
        raise LookupError(f"Project {project_id} not found")
    return project_url(slugs[0], slugs[1], path)
