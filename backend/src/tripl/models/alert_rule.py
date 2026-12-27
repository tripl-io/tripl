from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.domain_enums import AlertMessageFormat
from tripl.models.enum_types import db_enum

if TYPE_CHECKING:
    from tripl.models.alert_destination import AlertDestination
    from tripl.models.alert_rule_filter import AlertRuleFilter

# Default minimum ``|actual - expected| / |expected| * 100`` for volume and catalog
# metric anomalies. Other scopes return before this gate in
# ``alerting_matching.rule_matches_anomaly``, and a zero expectation skips it. A drop in
# a count never exceeds 100, so a default near 100 hides all but total outages. A lower
# default sends many more messages. Keep equal to the frontend
# ``DEFAULT_RULE_MIN_PERCENT_DELTA``.
DEFAULT_MIN_PERCENT_DELTA = 30.0


class AlertRule(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "alert_rules"
    __table_args__ = (
        Index("ix_alert_rule_destination", "destination_id"),
        Index("ix_alert_rule_scan_config", "scan_config_id"),
    )

    destination_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("alert_destinations.id", ondelete="CASCADE"),
    )
    # Optional scan binding; ``None`` covers every scan in the project. Uses
    # SET NULL (not CASCADE) so deleting a scan keeps the rule and delivery
    # history, and ``scan_service.delete_scan_config`` disables unbound rules
    # so they do not widen silently to the whole project.
    scan_config_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("scan_configs.id", ondelete="SET NULL"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(255))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    include_project_total: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default="true",
    )
    include_event_types: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default="true",
    )
    include_events: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    include_schema_drifts: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
    )
    include_distribution_drifts: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
    )
    include_variable_value_drifts: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
    )
    # Opt-in to app-version release-regression signals (events that disappeared
    # or dropped in the latest release). Off by default, like the drift toggles,
    # so regressions are a deliberate subscription rather than riding on the
    # generic event/event-type anomaly rules.
    include_release_regressions: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
    )
    # Opt-in to anomalies on user-defined catalog metric series (scope_type
    # ``metric``). Off by default — SAFE OFF — so metric anomalies only deliver
    # when a rule deliberately subscribes to them.
    include_metrics: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
    )
    # Opt-in to late or overdue scan alerts (one ``source_freshness`` candidate
    # per scan).
    include_source_freshness: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
    )
    # Opt-in to open ``LifecycleFinding`` alerts (sunset overdue or silent
    # successor).
    include_lifecycle: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
    )
    # Opt-in to open ``PropertyDrift`` alerts (new, missing required, or type
    # change).
    include_property_drifts: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
    )
    # Email owners of affected event types and catalog metrics via
    # ``worker.tasks.alert_owner_notify.notify_owners`` after delivery.
    # Failures there never fail the main delivery.
    notify_owners: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
    )
    # Append an LLM explanation to delivered alerts when AI features are enabled.
    ai_explanation_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
    )
    confirm_hourly_anomalies: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    notify_on_spike: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    notify_on_drop: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    min_percent_delta: Mapped[float] = mapped_column(
        Float,
        default=DEFAULT_MIN_PERCENT_DELTA,
        server_default=str(DEFAULT_MIN_PERCENT_DELTA),
    )
    min_absolute_delta: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    min_expected_count: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    cooldown_minutes: Mapped[int] = mapped_column(Integer, default=1440, server_default="1440")
    message_template: Mapped[str | None] = mapped_column(Text, nullable=True)
    items_template: Mapped[str | None] = mapped_column(Text, nullable=True)
    message_format: Mapped[str] = mapped_column(
        db_enum(AlertMessageFormat, "alert_message_format"),
        default=AlertMessageFormat.plain.value,
        server_default=AlertMessageFormat.plain.value,
    )
    # Timed monitor snooze: muted while in the future; ``None`` means NOT muted
    # (opposite of ``AlertCorrelationState.muted_until``; use ``enabled`` to
    # disable permanently). Checked in ``dispatch_candidates_for_rule``,
    # ``alert_flush._build_digest``, ``guards.assert_rule_still_active``,
    # ``alert_owner_notify._rule_is_muted``, and ``alerting_monitors.is_rule_muted``.
    # Rule state updates still run before dispatch so firing scopes clear normally.
    muted_until: Mapped[datetime | None] = mapped_column(nullable=True)

    destination: Mapped[AlertDestination] = relationship(back_populates="rules")
    filters: Mapped[list[AlertRuleFilter]] = relationship(
        back_populates="rule",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="AlertRuleFilter.position",
    )
