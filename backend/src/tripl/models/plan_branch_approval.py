from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, UUIDMixin


class PlanBranchApproval(UUIDMixin, Base):
    """Per-user approval of a working branch, pinned to its ``plan_hash``.

    Deleted on ``submit``, ``request_changes`` and ``reopen``. Merge gates ignore
    rows whose ``plan_hash`` is NULL or does not match the current branch content,
    and rows whose user was deleted (NULL ``user_id``).
    """

    __tablename__ = "plan_branch_approvals"
    __table_args__ = (UniqueConstraint("branch_id", "user_id", name="uq_plan_branch_approval"),)

    branch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plan_branches.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    approved_at: Mapped[datetime] = mapped_column(server_default=func.now())
    plan_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
