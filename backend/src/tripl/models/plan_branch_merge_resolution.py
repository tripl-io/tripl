from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.domain_enums import MergeResolutionChoice
from tripl.models.enum_types import db_enum


class PlanBranchMergeResolution(UUIDMixin, TimestampMixin, Base):
    """Per-field 3-way conflict resolution (``ours`` or ``theirs``) on a branch.

    Deleted on ``submit``, ``request_changes`` and ``reopen``, and when an update
    from main replaces the merge base. The conflict is unresolved again once
    ``main_value_hash`` no longer matches main's current value.
    """

    __tablename__ = "plan_branch_merge_resolutions"
    __table_args__ = (
        UniqueConstraint(
            "branch_id",
            "entity_type",
            "entity_name",
            "field_name",
            name="uq_plan_branch_merge_resolution",
        ),
    )

    branch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plan_branches.id", ondelete="CASCADE"))
    entity_type: Mapped[str] = mapped_column(String(40))
    entity_name: Mapped[str] = mapped_column(String(255))
    field_name: Mapped[str] = mapped_column(String(80))
    # "ours" keeps main's value, "theirs" takes the branch's value. There is no
    # default: a conflict without a current choice blocks the merge.
    choice: Mapped[str] = mapped_column(db_enum(MergeResolutionChoice, "merge_resolution_choice"))
    # Reserved for future custom-value resolutions. The merge engine does not use it.
    custom_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    # sha256 of main's value the choice was made against; NULL never settles a merge.
    main_value_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
