from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Float,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, UUIDMixin
from tripl.models.domain_enums import (
    MetricScopeType,
    ReleaseComparabilityReason,
    ReleaseRegressionKind,
)
from tripl.models.enum_types import db_enum


class ReleaseRegression(UUIDMixin, Base):
    """Per-release ``missing`` or ``volume_drop`` regression for an event or type.

    One row per ``(scan_config_id, scope_type, scope_ref, version)``.
    ``worker.tasks.metrics.regression`` deletes and rewrites a scan's rows on every
    pass, so never keep a reference to a row id. The model itself is defined in
    ``tripl.core.analyzers.release_regression``, which has no database access.
    """

    __tablename__ = "release_regressions"
    __table_args__ = (
        UniqueConstraint(
            "scan_config_id",
            "scope_type",
            "scope_ref",
            "version",
            name="uq_release_regression_scope_version",
        ),
        Index("ix_release_regression_event", "event_id"),
        Index("ix_release_regression_event_type", "event_type_id"),
    )

    scan_config_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scan_configs.id", ondelete="CASCADE"),
    )
    scope_type: Mapped[str] = mapped_column(db_enum(MetricScopeType, "metric_scope_type"))
    scope_ref: Mapped[str] = mapped_column(String(64))
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("events.id", ondelete="SET NULL"),
        nullable=True,
    )
    event_type_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("event_types.id", ondelete="SET NULL"),
        nullable=True,
    )
    app_version_column: Mapped[str] = mapped_column(String(255))
    version: Mapped[str] = mapped_column(String(500))  # the release under test (v_new)
    previous_version: Mapped[str] = mapped_column(String(500))  # baseline release (v_prev)
    kind: Mapped[str] = mapped_column(db_enum(ReleaseRegressionKind, "release_regression_kind"))
    observed_count: Mapped[int] = mapped_column(BigInteger)
    expected_count: Mapped[float] = mapped_column(Float)
    ratio: Mapped[float] = mapped_column(Float)
    share_prev: Mapped[float] = mapped_column(Float)
    share_new: Mapped[float] = mapped_column(Float)
    release_share: Mapped[float] = mapped_column(Float)
    window_from: Mapped[datetime]
    window_to: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ReleaseComparability(UUIDMixin, Base):
    """Release comparability verdict per ``(scan_config_id, scope_type)``.

    Rewritten with ``ReleaseRegression``, so a clean release differs from one that
    cannot be judged. ``version``/``previous_version`` are the compared pair: NULL for
    ``no_baseline``, and the predecessor's pair when ``handed_over``. Read the newest
    release from ``latest_active_version``, never from ``version``.
    ``latest_release_share`` is that newest release's traffic share, or NULL when
    no comparison could be made.
    """

    __tablename__ = "release_comparabilities"
    __table_args__ = (
        UniqueConstraint(
            "scan_config_id",
            "scope_type",
            name="uq_release_comparability_scan_scope",
        ),
    )

    scan_config_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scan_configs.id", ondelete="CASCADE"),
    )
    scope_type: Mapped[str] = mapped_column(db_enum(MetricScopeType, "metric_scope_type"))
    app_version_column: Mapped[str] = mapped_column(String(255))
    version: Mapped[str | None] = mapped_column(String(500), nullable=True)
    previous_version: Mapped[str | None] = mapped_column(String(500), nullable=True)
    comparable: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str] = mapped_column(
        db_enum(ReleaseComparabilityReason, "release_comparability_reason")
    )
    latest_active_version: Mapped[str | None] = mapped_column(String(500), nullable=True)
    latest_release_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    handed_over: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    emerging_share: Mapped[float] = mapped_column(Float)
    # The bound ``emerging_share`` was tested against, stored rather than read
    # from config at render time so the number an operator sees is the one the
    # verdict was actually made with.
    max_emerging_share: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
