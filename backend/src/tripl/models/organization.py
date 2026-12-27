"""Organizations: the tenant boundary above projects.

Every project, data source, API key, and invitation belongs to one organization.
Their ``organization_id`` columns have no ORM or server default so writes must
supply the bound organization (``tripl.context``) rather than silently falling
back to ``DEFAULT_ORG_ID``. ``organization_members.role`` is the source of
truth for organization-level permissions.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.elements import ColumnElement

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.domain_enums import OrganizationRole, OrganizationStatus, ProjectMemberRole
from tripl.models.enum_types import db_enum

#: The organization every pre-organization row was migrated into. A fixed,
#: well-known id rather than a generated one, so the migration, the audit-log default
#: and the test fixtures all name the same row without looking it up.
DEFAULT_ORG_ID = uuid.UUID("00000000-0000-0000-0000-00000000d0f1")
DEFAULT_ORG_SLUG = "default"
DEFAULT_ORG_NAME = "Default organization"


class _DefaultOrgIdLiteral(ColumnElement[uuid.UUID]):
    """Dialect-specific DDL literal for ``DEFAULT_ORG_ID``.

    Emits native ``uuid`` on PostgreSQL and 32-char hex on SQLite so test
    schemas reference the same default organization row.
    """

    inherit_cache = True
    type = sa.Uuid()


@compiles(_DefaultOrgIdLiteral)
def _compile_default_org_id(element: _DefaultOrgIdLiteral, compiler: SQLCompiler, **kw: Any) -> str:
    return f"'{DEFAULT_ORG_ID.hex}'"


@compiles(_DefaultOrgIdLiteral, "postgresql")
def _compile_default_org_id_pg(
    element: _DefaultOrgIdLiteral, compiler: SQLCompiler, **kw: Any
) -> str:
    return f"'{DEFAULT_ORG_ID}'::uuid"


def default_org_server_default() -> _DefaultOrgIdLiteral:
    """DDL default for ``audit_log.organization_id`` (the only table using it).

    Projects, data sources, API keys, and invitations intentionally have no
    default so missing organization context fails on NOT NULL.
    """
    return _DefaultOrgIdLiteral()


def default_organization_values() -> dict[str, Any]:
    """The default organization's row, for the fixtures that seed it."""
    return {
        "id": DEFAULT_ORG_ID,
        "slug": DEFAULT_ORG_SLUG,
        "name": DEFAULT_ORG_NAME,
    }


#: The values ``organizations.default_project_role`` may hold. The column shares
#: the ``project_member_role`` type, which has no ``owner`` either; the CHECK
#: states the rule where it is enforced.
DEFAULT_PROJECT_ROLE_CHECK = "default_project_role IN ('none', 'viewer', 'editor')"


class Organization(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "organizations"
    __table_args__ = (
        CheckConstraint(DEFAULT_PROJECT_ROLE_CHECK, name="ck_organizations_default_project_role"),
    )

    slug: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    # Project role granted when a member has no ``project_members`` row
    # (``none``, ``viewer``, or ``editor``; resolved in
    # ``services.projects.project_access``). Explicit rows, including ``none``, win.
    default_project_role: Mapped[str] = mapped_column(
        db_enum(ProjectMemberRole, "project_member_role"),
        default=ProjectMemberRole.none.value,
        server_default=ProjectMemberRole.none.value,
        nullable=False,
    )
    # ``deleting`` hides the organization until the purge job removes the row.
    # ``suspended`` stays listed for its members, but their org-scoped requests get
    # 403. Filter with ``ORG_IS_ACTIVE`` or ``ORG_IS_VISIBLE`` from
    # ``services.orgs.org_resolution``.
    status: Mapped[str] = mapped_column(
        db_enum(OrganizationStatus, "organization_status"),
        default=OrganizationStatus.active.value,
        server_default=OrganizationStatus.active.value,
        nullable=False,
    )
    # Set when suspended by a platform admin and cleared on unsuspend.
    # ``suspended_reason`` is operator-facing only.
    suspended_at: Mapped[datetime | None] = mapped_column(nullable=True)
    suspended_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class OrganizationMember(UUIDMixin, TimestampMixin, Base):
    """A user's membership of one organization, with their organization role."""

    __tablename__ = "organization_members"
    __table_args__ = (
        UniqueConstraint("organization_id", "user_id", name="uq_organization_member"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(
        db_enum(OrganizationRole, "organization_member_role"),
        default=OrganizationRole.member.value,
    )
