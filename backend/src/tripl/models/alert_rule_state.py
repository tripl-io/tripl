from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.domain_enums import MetricScopeType
from tripl.models.enum_types import db_enum


class AlertRuleState(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "alert_rule_states"
    __table_args__ = (
        UniqueConstraint(
            "rule_id",
            "scan_config_id",
            "scope_type",
            "scope_ref",
            name="uq_alert_rule_state_scope",
        ),
        # Covers project-global scopes (``alerting_matching.PROJECT_GLOBAL_SCOPE_TYPES``:
        # ``metric`` and ``lifecycle``), which store NULL ``scan_config_id``. SQL treats
        # NULLs as distinct, so the constraint above would allow duplicate cooldown rows.
        # ``rule_id`` already scopes a row to one project. Keep ``sqlite_where``: without
        # it the SQLite test schema would apply this index to config-scoped rows too.
        Index(
            "uq_alert_rule_state_metric_scope",
            "rule_id",
            "scope_type",
            "scope_ref",
            unique=True,
            postgresql_where=text("scan_config_id IS NULL"),
            sqlite_where=text("scan_config_id IS NULL"),
        ),
        Index("ix_alert_rule_state_rule", "rule_id"),
        Index("ix_alert_rule_state_scan", "scan_config_id"),
    )

    rule_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("alert_rules.id", ondelete="CASCADE"),
    )
    # Firing scan config. NULL for project-global scopes
    # (``dispatch._scope_partition_id``), so all configs share one cooldown and
    # deleting a config does not cascade to the row.
    scan_config_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("scan_configs.id", ondelete="CASCADE"),
        nullable=True,
    )
    scope_type: Mapped[str] = mapped_column(db_enum(MetricScopeType, "metric_scope_type"))
    scope_ref: Mapped[str] = mapped_column(String(64))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    opened_at: Mapped[datetime | None] = mapped_column(nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_anomaly_bucket: Mapped[datetime | None] = mapped_column(nullable=True)
    last_notified_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_notified_delivery_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("alert_deliveries.id", ondelete="SET NULL"),
        nullable=True,
    )
