from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.enum_types import db_enum

if TYPE_CHECKING:
    from tripl.models.alert_delivery import AlertDelivery
    from tripl.models.alert_rule import AlertRule


class AlertDestinationType(enum.StrEnum):
    slack = "slack"
    telegram = "telegram"
    webhook = "webhook"
    email = "email"
    jira = "jira"
    linear = "linear"
    pagerduty = "pagerduty"
    teams = "teams"
    # Local non-sendable sink allowed only on ``Project.is_demo`` projects.
    # Carries no credentials and records deliveries locally without network I/O.
    demo_sink = "demo_sink"


class AlertDestination(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "alert_destinations"
    __table_args__ = (Index("ix_alert_destination_project", "project_id"),)

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
    )
    type: Mapped[str] = mapped_column(db_enum(AlertDestinationType, "alert_destination_type"))
    name: Mapped[str] = mapped_column(String(255))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # Whether this destination also receives the weekly plan digest
    # (``send_weekly_plan_digest``, Slack and email only). Turning it off stops
    # only the digest, not the alerts.
    weekly_digest_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true"
    )
    # Whether this destination receives the plan change feed: a short changelog
    # posted when a branch merges (Slack and webhook only). Off by default, and
    # separate from alert rules: opting in never routes alerts, and an alert
    # rule never routes plan changes.
    plan_changes_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    # Demo-only, and only on a ``demo_sink``: the FIRST send attempt of each
    # delivery fails with a labelled simulated error, so a demo can show a
    # failed delivery and its Retry without reaching anything real (the second
    # attempt succeeds). Set by the demo seeder alone; no API field writes it.
    simulate_first_attempt_failure: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    # 5-field cron expression in ``Project.timezone`` for batched digests
    # (parsed by ``core/alert_schedule.parse_cron``). ``None`` sends alerts
    # immediately after each metrics collection.
    delivery_schedule_cron: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # Scheduled fire instant (UTC) of the last flushed digest window. Never write
    # ``now()`` on a flush: two workers must compute the same value, so that one
    # loses the compare-and-set in ``worker/tasks/alert_flush``. Setting or changing
    # a cadence seeds it with ``now()``, so rows already buffered wait for the next
    # fire. NULL when there is no cadence or the destination was disabled. A time
    # repeated at the autumn clock change is two instants, and both are flushed.
    last_flushed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    webhook_url_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    bot_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    chat_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Generic webhook channel: arbitrary https endpoint + optional secret header.
    target_url_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    webhook_header_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    webhook_header_value_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Email channel: per-destination recipient list (comma-separated string), plus
    # optional from-address and subject-template overrides. SMTP credentials live
    # at the instance level (settings.smtp_*) so destinations stay credential-free.
    email_recipients: Mapped[str | None] = mapped_column(Text, nullable=True)
    email_from_address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    email_subject_template: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Jira channel: REST API v3 — Basic auth with auth_email + api_token (encrypted),
    # creates an issue per delivery on jira_project_key with jira_issue_type.
    jira_base_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    jira_auth_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    jira_api_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    jira_project_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    jira_issue_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Linear channel: GraphQL — Authorization header with api_key (encrypted),
    # creates an issue on linear_team_id with optional state + label ids (CSV).
    linear_api_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    linear_team_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    linear_state_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    linear_label_ids: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    # PagerDuty channel: Events API v2 — the integration ("routing") key is the
    # only credential and is encrypted; severity is one of critical / error /
    # warning / info (NULL reads as error). The endpoint is fixed, not stored.
    pagerduty_routing_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    pagerduty_severity: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Microsoft Teams channel: an incoming-webhook or Workflows URL. The URL is
    # the credential (anyone holding it can post), so it is encrypted like the
    # Slack webhook.
    teams_webhook_url_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)

    rules: Mapped[list[AlertRule]] = relationship(
        back_populates="destination",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    deliveries: Mapped[list[AlertDelivery]] = relationship(
        back_populates="destination",
        cascade="all, delete-orphan",
    )
