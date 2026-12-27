from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin

CHECK_CALL_STATUSES = ("ok", "warning", "error", "dynamic")


class CheckRun(UUIDMixin, TimestampMixin, Base):
    """Summary of one uploaded ``tripl check`` run.

    Per project, repository and ``check_root``, only the newest default-branch run is
    ``is_current`` and keeps its :class:`CheckRunCall` rows. Age is compared by
    ``pipeline_created_at``, or by ``committed_at`` when either run lacks it. Runs that
    are not current are deleted after ``CHECK_RUN_RETENTION_DAYS``.
    """

    __tablename__ = "check_runs"
    __table_args__ = (
        Index("ix_check_runs_project_created", "project_id", "created_at"),
        Index(
            "ix_check_runs_project_repository_current",
            "project_id",
            "repository",
            "check_root",
            "is_current",
        ),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    # What the CI system calls the repository (GitLab's CI_PROJECT_PATH,
    # GitHub's GITHUB_REPOSITORY): one project can be checked from several.
    repository: Mapped[str] = mapped_column(String(255))
    # The directory the check scanned, relative to the repository root; ``.``
    # for the root. Several apps in one repository keep a snapshot each.
    check_root: Mapped[str] = mapped_column(String(1000), default=".", server_default=".")
    # The repository's web address, for links to a file and line.
    repository_url: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    commit_sha: Mapped[str] = mapped_column(String(64))
    ref: Mapped[str] = mapped_column(String(255))
    default_branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # A merge request or pull request pipeline: never the default branch's run.
    merge_request: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false())
    # A branch run whose ``ref`` is the repository's default branch.
    is_default_branch: Mapped[bool] = mapped_column(Boolean)
    # The latest default-branch run of its repository and ``check_root``; it keeps its calls.
    is_current: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false())
    pipeline_url: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    # What the CI said about when: they order two default-branch runs.
    pipeline_created_at: Mapped[datetime | None] = mapped_column(nullable=True)
    committed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    strict: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false())
    calls_total: Mapped[int] = mapped_column(Integer)
    calls_ok: Mapped[int] = mapped_column(Integer)
    calls_warning: Mapped[int] = mapped_column(Integer)
    calls_error: Mapped[int] = mapped_column(Integer)
    calls_dynamic: Mapped[int] = mapped_column(Integer)
    uploaded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class CheckRunCall(UUIDMixin, Base):
    """One tracking call from a current default-branch :class:`CheckRun`.

    ``event_id`` is NULL when unresolved or if the event was deleted;
    ``identity`` keeps the observed name. ``findings`` stores
    ``{code, severity, message, field, suppressed}`` dicts.
    """

    __tablename__ = "check_run_calls"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ok', 'warning', 'error', 'dynamic')", name="ck_check_run_call_status"
        ),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("check_runs.id", ondelete="CASCADE"), index=True
    )
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("events.id", ondelete="SET NULL"), nullable=True, index=True
    )
    event_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    name: Mapped[str | None] = mapped_column(String(500), nullable=True)
    identity: Mapped[str | None] = mapped_column(String(500), nullable=True)
    path: Mapped[str] = mapped_column(String(1000))
    line: Mapped[int] = mapped_column(Integer)
    column: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    findings: Mapped[list[dict[str, Any]]] = mapped_column(sa.JSON, default=list)
