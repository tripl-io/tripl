from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, cast

from sqlalchemy import (
    JSON,
    Boolean,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    insert,
    select,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.enum_types import db_enum

if TYPE_CHECKING:
    from sqlalchemy.engine.interfaces import ExecutionContext

    from tripl.models.project import Project


class BranchKind(enum.StrEnum):
    main = "main"
    working = "working"


# Internal invariant: the ``main`` branch stores ``status="merged"``, so write
# guards must check ``kind == BranchKind.main`` BEFORE checking ``status`` or
# main writes will wrongly return 409.
class BranchStatus(enum.StrEnum):
    """Review status of a working branch.

    The main branch always reports ``merged``, which says nothing about its state:
    use ``kind`` to recognise it.
    """

    draft = "draft"
    ready_for_review = "ready_for_review"
    changes_requested = "changes_requested"
    approved = "approved"
    merged = "merged"
    closed = "closed"


class PlanBranch(UUIDMixin, TimestampMixin, Base):
    """A branch of a project's tracking plan.

    Every project has one ``kind="main"`` live plan; working branches hold
    isolated copies of design-time plan entities for review and merge.
    """

    __tablename__ = "plan_branches"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_plan_branch_project_name"),
        Index("ix_plan_branch_project_target", "project_id", "target_version"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
    )
    name: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(
        db_enum(BranchKind, "plan_branch_kind"), default=BranchKind.working.value
    )
    status: Mapped[str] = mapped_column(
        db_enum(BranchStatus, "plan_branch_status"),
        default=BranchStatus.draft.value,
        server_default=BranchStatus.draft.value,
    )
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Snapshot of main that a merge compares against. Taken when the branch opens and
    # replaced by Update from main.
    base_revision_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("plan_revisions.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    # True when every copied event and relation carries ``origin_id`` so
    # deletions and namesakes resolve by origin id rather than by natural name.
    origin_ids_complete: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="false", nullable=False
    )
    merged_at: Mapped[datetime | None] = mapped_column(nullable=True)
    merged_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    # The app version this branch is expected to ship in, as the user typed it.
    # Matched against scan version values with ``tripl.semver``; editable after
    # merge (``release_target_service``).
    target_version: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Main-branch ids of the events the merge added or changed. Set at merge.
    # NULL = unknown (merged before this was saved, no ticket); [] = none.
    scope_event_ids: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)

    project: Mapped[Project] = relationship()


def default_branch_id(context: ExecutionContext) -> uuid.UUID | None:
    """Column default resolving (or creating) the project's ``main`` branch id.

    Used when an INSERT omits ``branch_id`` (worker scan discovery and test
    seeds); API services set ``branch_id`` explicitly. Uses the active
    connection so it works in both sync and async sessions.
    """
    params = context.get_current_parameters()  # type: ignore[attr-defined]
    project_id = params.get("project_id")
    if project_id is None:
        return None
    conn = context.connection
    table = PlanBranch.__table__
    existing = conn.execute(
        select(table.c.id).where(
            table.c.project_id == project_id,
            table.c.kind == BranchKind.main.value,
        )
    ).first()
    if existing is not None:
        return cast(uuid.UUID, existing[0])
    new_id = uuid.uuid4()
    conn.execute(
        insert(PlanBranch).values(
            id=new_id,
            project_id=project_id,
            name="main",
            kind=BranchKind.main.value,
            status=BranchStatus.merged.value,
            description="",
        )
    )
    return new_id
