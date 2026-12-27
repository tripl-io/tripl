from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.enum_types import db_enum

# Reuse the shared lifecycle states (pending/running/completed/failed).
from tripl.models.scan_job import ScanJobStatus


class ScanDryRunJob(UUIDMixin, TimestampMixin, Base):
    """Async dry-run job previewing what a draft or saved scan would create.

    Separate from ``ScanPreviewJob`` because it runs the full ``GROUP BY ALL``
    scan query. When ``scan_config_id`` is set, draft columns are ignored;
    output is stored in ``result_summary``.
    """

    __tablename__ = "scan_dry_run_jobs"
    __table_args__ = (Index("ix_scan_dry_run_job_project", "project_id"),)

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    # Saved-config path (API/agent callers). NULL for a draft from the form.
    scan_config_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("scan_configs.id", ondelete="CASCADE"), nullable=True
    )
    # Draft path. NULL only when ``scan_config_id`` is set.
    data_source_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("data_sources.id", ondelete="CASCADE"), nullable=True
    )
    base_query: Mapped[str | None] = mapped_column(Text, nullable=True)
    event_type_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("event_types.id", ondelete="SET NULL"), nullable=True
    )
    event_type_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    time_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    event_name_format: Mapped[str | None] = mapped_column(String(500), nullable=True)
    event_group_rules: Mapped[list[dict[str, object]]] = mapped_column(sa.JSON, default=list)
    json_value_paths: Mapped[list[str]] = mapped_column(sa.JSON, default=list)
    # Draft setup preset and its columns; see ``ScanConfig``.
    setup_preset: Mapped[str] = mapped_column(String(32), default="custom", server_default="custom")
    event_name_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    properties_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Draft string columns parsed as JSON; see ``ScanConfig``.
    json_string_columns: Mapped[list[str]] = mapped_column(
        sa.JSON, default=list, server_default="[]"
    )
    cardinality_threshold: Mapped[int] = mapped_column(Integer, default=100)
    app_version_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    platform_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    scan_lookback_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    auto_create_events: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    sample_row_limit: Mapped[int] = mapped_column(Integer, default=5000)

    status: Mapped[str] = mapped_column(
        db_enum(ScanJobStatus, "scan_job_status"), default=ScanJobStatus.pending.value
    )
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    result_summary: Mapped[dict[str, object] | None] = mapped_column(sa.JSON, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
