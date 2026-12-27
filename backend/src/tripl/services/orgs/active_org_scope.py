"""SQL predicates restricting scheduled worker queries to ``active`` organizations.

Scheduled tasks skip ``suspended`` organizations (paused until unsuspended) and
``deleting`` organizations (being purged). Keep all scheduler queries on these
helpers so "active" has one definition. Imports models only so workers can use
it without the request stack.
"""

from __future__ import annotations

import uuid

from sqlalchemy import Select, select
from sqlalchemy.orm import QueryableAttribute
from sqlalchemy.sql.elements import ColumnElement

from tripl.models.domain_enums import OrganizationStatus
from tripl.models.organization import Organization
from tripl.models.project import Project


def active_org_ids() -> Select[uuid.UUID]:
    """``SELECT id FROM organizations WHERE status = 'active'``, for ``IN``."""
    return select(Organization.id).where(Organization.status == OrganizationStatus.active.value)


def active_org_project_ids() -> Select[uuid.UUID]:
    """The ids of every project of an ``active`` organization, for ``IN``."""
    return select(Project.id).where(Project.organization_id.in_(active_org_ids()))


def project_in_active_org() -> ColumnElement[bool]:
    """For a statement that already has ``projects`` in its FROM clause."""
    return Project.organization_id.in_(active_org_ids())


def in_active_org(
    project_id: ColumnElement[uuid.UUID] | QueryableAttribute[uuid.UUID],
) -> ColumnElement[bool]:
    """``project_id`` (a column of the enclosing query) is a project of an active org."""
    return project_id.in_(active_org_project_ids())
