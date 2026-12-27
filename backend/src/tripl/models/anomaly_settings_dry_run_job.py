from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.domain_enums import AnomalyDryRunStatus


class AnomalySettingsDryRunJob(UUIDMixin, TimestampMixin, Base):
    """Dry-run job comparing saved vs draft detector settings over ``weeks``.

    The run writes no detection rows and sends no alerts. The row snapshots both sets
    and hashes the overrides, so a later change to saved settings or overrides marks it
    stale. ``status`` is an ``AnomalyDryRunStatus`` string, not a native enum.
    """

    __tablename__ = "anomaly_settings_dry_run_jobs"
    __table_args__ = (
        Index("ix_anomaly_dry_run_job_project", "project_id"),
        Index("ix_anomaly_dry_run_job_status_created", "status", "created_at"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    ignore_overrides: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    weeks: Mapped[int] = mapped_column(Integer, default=2)
    window_start: Mapped[datetime]
    window_end: Mapped[datetime]

    # The detector settings in force on each side, and a hash of the stored per-scope
    # overrides at the time of the request.
    saved_settings: Mapped[dict[str, object]] = mapped_column(sa.JSON, default=dict)
    draft_settings: Mapped[dict[str, object]] = mapped_column(sa.JSON, default=dict)
    overrides_fingerprint: Mapped[str] = mapped_column(String(64), default="")

    status: Mapped[str] = mapped_column(String(16), default=AnomalyDryRunStatus.pending.value)
    scopes_total: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    scopes_done: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    heartbeat_at: Mapped[datetime | None] = mapped_column(nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(nullable=True)

    result_summary: Mapped[dict[str, object] | None] = mapped_column(sa.JSON, nullable=True)
    # The differing signals, newest bucket first, capped (see the service).
    signals: Mapped[list[dict[str, object]] | None] = mapped_column(sa.JSON, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
