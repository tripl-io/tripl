from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy import ForeignKey, Index, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.enum_types import db_enum

if TYPE_CHECKING:
    from tripl.models.scan_config import ScanConfig


class ScanJobStatus(enum.StrEnum):
    pending = "pending"
    running = "running"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"


class ScanJob(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "scan_jobs"
    __table_args__ = (
        # The per-config history lookbacks and Scans tab list use newest-first
        # top-N reads. The dispatcher's active-job scan is oldest-first and
        # unbounded so it can reap stale work; this index serves that range
        # scan too. Supersedes the standalone
        # ix_scan_job_config, whose one column is this index's prefix, so the
        # ON DELETE CASCADE from scan_configs is still served.
        Index("ix_scan_job_config_created", "scan_config_id", "created_at"),
    )

    scan_config_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scan_configs.id", ondelete="CASCADE")
    )
    status: Mapped[str] = mapped_column(
        db_enum(ScanJobStatus, "scan_job_status"), default=ScanJobStatus.pending.value
    )
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    result_summary: Mapped[dict[str, object] | None] = mapped_column(sa.JSON, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Worker job id (the column keeps its old name), recorded once the task
    # starts, so a user-triggered cancel can best-effort cancel a queued job.
    celery_task_id: Mapped[str | None] = mapped_column(Text, nullable=True)

    # What a replay continues from when another worker takes it over: the chunks
    # done and everything counted in them. Unbounded and internal, so it is loaded
    # only on request and no response schema carries it.
    replay_cursor: Mapped[dict[str, Any] | None] = mapped_column(
        sa.JSON(none_as_null=True), nullable=True, deferred=True
    )

    scan_config: Mapped[ScanConfig] = relationship(back_populates="scan_jobs")

    @validates("status")
    def _drop_cursor_when_closed(self, _key: str, status: str) -> str:
        """A closed job is never resumed, whoever closes it: worker, reaper or user."""
        if status not in (ScanJobStatus.pending.value, ScanJobStatus.running.value):
            self.replay_cursor = None
        return status
