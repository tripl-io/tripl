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


class ScanPreviewJob(UUIDMixin, TimestampMixin, Base):
    """Async warehouse preview of an unsaved scan-config draft.

    Runs in the worker to avoid gateway timeouts, storing the draft inputs on
    the row and the preview payload in ``result_summary``.
    """

    __tablename__ = "scan_preview_jobs"
    __table_args__ = (Index("ix_scan_preview_job_project", "project_id"),)

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    data_source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("data_sources.id", ondelete="CASCADE")
    )
    base_query: Mapped[str] = mapped_column(Text)
    json_value_paths: Mapped[list[str]] = mapped_column(sa.JSON, default=list)
    row_limit: Mapped[int] = mapped_column(Integer, default=10)
    time_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    scan_lookback_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Preset columns for ``event_properties``; when both are set, fast preview
    # also summarizes sampled events and properties.
    event_name_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    properties_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Draft string columns parsed as JSON; see ``ScanConfig``.
    json_string_columns: Mapped[list[str]] = mapped_column(
        sa.JSON, default=list, server_default="[]"
    )
    # When true, the worker runs the (slow) JSON path discovery instead of the
    # fast columns+rows preview. Drives the "Discover JSON keys" action.
    include_json_paths: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=sa.false(), nullable=False
    )

    status: Mapped[str] = mapped_column(
        db_enum(ScanJobStatus, "scan_job_status"), default=ScanJobStatus.pending.value
    )
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    result_summary: Mapped[dict[str, object] | None] = mapped_column(sa.JSON, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
