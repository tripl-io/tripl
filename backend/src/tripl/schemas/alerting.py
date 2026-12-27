import uuid
from datetime import datetime
from typing import Literal, Self, cast

from pydantic import (
    BaseModel,
    Field,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)
from sqlalchemy import Table

from tripl.alert_channel_fields import CHANNEL_FIELD_BY_NAME, CHANNEL_FIELDS
from tripl.alert_templates import percent_delta_of, percent_delta_or_none
from tripl.alerting_matching import AlertMatchCandidate
from tripl.alerting_validation import normalize_optional_secret, normalize_required_text
from tripl.core.alert_schedule import parse_cron
from tripl.core.bucketing import to_utc
from tripl.models.alert_delivery import AlertDeliveryStatus
from tripl.models.alert_delivery_item import trim_scope_name
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.alert_rule import DEFAULT_MIN_PERCENT_DELTA, AlertRule
from tripl.models.base import Base
from tripl.models.domain_enums import (
    AlertDriftType,
    AlertInboxStatus,
    AlertMessageFormat,
    AlertRuleFilterField,
    AlertRuleFilterOperator,
    AnomalyDirection,
    MetricScopeType,
)
from tripl.schemas.alert_owner import AlertOwnerNotificationResponse, AlertOwnerRef
from tripl.schemas.integers import INT32_MAX
from tripl.schemas.not_null_update import reject_explicit_nulls
from tripl.schemas.time_guards import require_future_instant

# Destinations with a delivery schedule ignore cooldown and batch firings into
# each scheduled digest (see ``dispatch.dispatch_candidates_for_rule``).
COOLDOWN_MINUTES_DESCRIPTION = (
    "Minutes before the same scope may alert again. Applies to destinations that send "
    "immediately only: a destination with a delivery schedule (a digest) ignores it, and "
    "each digest lists every incident that fired since the previous one."
)

# ``note`` records a note without changing the incident's status.
AlertInboxAction = Literal["acknowledge", "resolve", "mute", "reopen", "false_positive", "note"]


class AlertRuleFilterPayload(BaseModel):
    field: AlertRuleFilterField
    operator: AlertRuleFilterOperator
    values: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_filter(self) -> AlertRuleFilterPayload:
        if not self.values:
            raise ValueError("Filter must have at least one value")
        if self.operator in ("eq", "ne") and len(self.values) != 1:
            raise ValueError("Operators '=' and '!=' require exactly one value")
        if self.field == "direction":
            allowed = {"up", "down"}
            invalid = [value for value in self.values if value not in allowed]
            if invalid:
                raise ValueError(
                    "Direction filter values must be 'up' or 'down'",
                )
        else:
            for value in self.values:
                try:
                    uuid.UUID(value)
                except ValueError as exc:
                    raise ValueError(
                        f"Filter value for {self.field} must be a UUID",
                    ) from exc
        return self


class AlertRuleFilterResponse(AlertRuleFilterPayload):
    id: uuid.UUID


class AlertRuleBase(BaseModel):
    # Must equal the width of ``alert_rules.name``. Without the bound an overlong
    # name is a 500 on Postgres, while SQLite ignores the width and accepts it.
    # ``tests/test_alerting_service_regressions.py`` compares the two numbers.
    name: str | None = Field(None, max_length=255)
    enabled: bool | None = None
    # Limits the rule to one scan config. ``None`` covers every scan in the
    # project. On update, an explicit ``null`` widens the rule back to all scans.
    scan_config_id: uuid.UUID | None = None
    include_project_total: bool | None = None
    include_event_types: bool | None = None
    include_events: bool | None = None
    include_schema_drifts: bool | None = None
    include_distribution_drifts: bool | None = None
    include_variable_value_drifts: bool | None = None
    include_release_regressions: bool | None = None
    include_metrics: bool | None = None
    include_source_freshness: bool | None = None
    include_lifecycle: bool | None = None
    include_property_drifts: bool | None = None
    confirm_hourly_anomalies: bool | None = None
    notify_on_spike: bool | None = None
    notify_on_drop: bool | None = None
    ai_explanation_enabled: bool | None = None
    notify_owners: bool | None = None
    min_percent_delta: float | None = Field(None, ge=0)
    min_absolute_delta: float | None = Field(None, ge=0)
    min_expected_count: float | None = Field(None, ge=0)
    cooldown_minutes: int | None = Field(
        None, ge=1, le=INT32_MAX, description=COOLDOWN_MINUTES_DESCRIPTION
    )
    message_template: str | None = None
    items_template: str | None = None
    message_format: AlertMessageFormat | None = None
    filters: list[AlertRuleFilterPayload] | None = None

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        """Strip the rule name and reject whitespace-only values.

        Declared on the base so create and update enforce the same rule.
        ``None`` passes through to cover the declared ``str | None`` type;
        ``AlertRuleUpdate._reject_explicit_nulls`` rejects explicit nulls.
        """
        if value is None:
            return None
        return normalize_required_text(value, field_name="Rule name")

    @model_validator(mode="after")
    def validate_direction(self) -> AlertRuleBase:
        notify_on_spike = self.notify_on_spike
        notify_on_drop = self.notify_on_drop
        if notify_on_spike is False and notify_on_drop is False:
            raise ValueError("At least one alert direction must be enabled")
        return self


class AlertRuleCreate(AlertRuleBase):
    # Re-declared only to make it required. A re-declaration does not inherit the
    # base's ``Field``, so the bound has to be repeated here; ``normalize_name``
    # is registered per field NAME and keeps applying.
    name: str = Field(max_length=255)
    enabled: bool = True
    include_project_total: bool = True
    include_event_types: bool = True
    include_events: bool = True
    include_schema_drifts: bool = False
    include_distribution_drifts: bool = False
    include_variable_value_drifts: bool = False
    include_release_regressions: bool = False
    include_metrics: bool = False
    # Opt in to late or overdue scan alerts (one per scan config).
    include_source_freshness: bool = False
    # Opt in to event lifecycle findings (sunset overdue and silent successor).
    include_lifecycle: bool = False
    # Opt in to property drift alerts (new, missing required, or type change).
    include_property_drifts: bool = False
    confirm_hourly_anomalies: bool = False
    notify_on_spike: bool = True
    notify_on_drop: bool = True
    ai_explanation_enabled: bool = False
    # Also email owners of affected event types and catalog metrics.
    notify_owners: bool = False
    # Defaults to ``DEFAULT_MIN_PERCENT_DELTA``. Zero is valid for callers that
    # want every deviation.
    min_percent_delta: float = Field(DEFAULT_MIN_PERCENT_DELTA, ge=0)
    min_absolute_delta: float = Field(0, ge=0)
    min_expected_count: float = Field(0, ge=0)
    cooldown_minutes: int = Field(
        1440, ge=1, le=INT32_MAX, description=COOLDOWN_MINUTES_DESCRIPTION
    )
    message_template: str | None = None
    items_template: str | None = None
    message_format: AlertMessageFormat = AlertMessageFormat.plain
    filters: list[AlertRuleFilterPayload] = Field(default_factory=list)


def _not_null_fields(schema: type[BaseModel], model: type[Base]) -> set[str]:
    """The ``schema`` fields written to a NOT NULL column of ``model``."""
    columns = cast(Table, model.__table__).columns
    return {name for name in schema.model_fields if name in columns and not columns[name].nullable}


class AlertRuleUpdate(AlertRuleBase):
    # ``filters`` is a relationship, not a column: ``update_rule`` reads a null as
    # "not mentioned", so it is refused by name. ``[]`` is how filters are cleared.
    @model_validator(mode="before")
    @classmethod
    def _reject_explicit_nulls(cls, data: object) -> object:
        return reject_explicit_nulls(data, _not_null_fields(cls, AlertRule) | {"filters"})


class AlertRuleResponse(BaseModel):
    id: uuid.UUID
    destination_id: uuid.UUID
    scan_config_id: uuid.UUID | None
    name: str
    enabled: bool
    include_project_total: bool
    include_event_types: bool
    include_events: bool
    include_schema_drifts: bool
    include_distribution_drifts: bool
    include_variable_value_drifts: bool
    include_release_regressions: bool
    include_metrics: bool
    include_source_freshness: bool
    include_lifecycle: bool
    include_property_drifts: bool
    confirm_hourly_anomalies: bool
    notify_on_spike: bool
    notify_on_drop: bool
    ai_explanation_enabled: bool
    # Defaulted for older construction sites. ``rule_to_response`` always sets it.
    notify_owners: bool = False
    min_percent_delta: float
    min_absolute_delta: float
    min_expected_count: float
    cooldown_minutes: int = Field(description=COOLDOWN_MINUTES_DESCRIPTION)
    message_template: str | None
    items_template: str | None
    message_format: AlertMessageFormat
    filters: list[AlertRuleFilterResponse]
    # Effective mute state from ``alerting_monitors.is_rule_muted``. A lapsed
    # ``muted_until`` reports ``muted=False``.
    muted: bool
    muted_until: datetime | None
    # Lifetime delivery stats for this rule, matching ``MonitorDetailResponse``
    # field names. Do not confuse ``total_deliveries`` with
    # ``AlertInboxGroupResponse.delivery_count`` (deliveries within one incident).
    total_deliveries: int
    last_delivery_at: datetime | None
    last_delivery_status: AlertDeliveryStatus | None
    # Distinct non-null correlation groups under this rule. Deleting the rule
    # cascades its deliveries and removes these incidents from the inbox.
    incident_count: int
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


def _normalize_cadence(value: str | None) -> str | None:
    """Reject an unusable cadence at write time, naming the bad field.

    The worker degrades on a bad expression (logs and skips that
    destination) so one typo cannot stop every other digest — which is
    exactly why it must not be possible to store one from the API.
    """
    cleaned = " ".join((value or "").split())
    if not cleaned:
        return None
    parse_cron(cleaned)
    return cleaned


# The write-only secrets and the free-form URLs: a PATCH trims and validates them
# before the length bounds, so their refusals name the shape first.
_SECRET_CHANNEL_FIELDS = [name for name, field in CHANNEL_FIELD_BY_NAME.items() if field.secret]
_RAW_CHANNEL_FIELDS = [
    name for name, field in CHANNEL_FIELD_BY_NAME.items() if field.secret or field.url_label
]
_TEXT_CHANNEL_FIELDS = [name for name in CHANNEL_FIELD_BY_NAME if name not in _RAW_CHANNEL_FIELDS]
_REQUIRED_CHANNEL_FIELDS = [
    name for name, field in CHANNEL_FIELD_BY_NAME.items() if not field.optional
]
_OPTIONAL_CHANNEL_FIELDS = [name for name, field in CHANNEL_FIELD_BY_NAME.items() if field.optional]


class AlertDestinationCreate(BaseModel):
    type: AlertDestinationType
    # Must match ``alert_destinations.name`` (``String(255)``).
    name: str = Field(max_length=255)
    enabled: bool = True
    # Also send the weekly plan digest (Slack and email only; ignored otherwise).
    weekly_digest_enabled: bool = True
    # Opt in to the plan change feed (Slack and webhook only; 422 otherwise).
    plan_changes_enabled: bool = False
    # 5-field cron expression in the project's timezone for digest batching.
    # ``None`` or omitted sends alerts immediately after collection.
    delivery_schedule_cron: str | None = Field(None, max_length=120)
    webhook_url: str | None = None
    bot_token: str | None = None
    # Each ``max_length`` equals the width of its ``alert_destinations`` column.
    # ``tests/test_alerting_service_regressions.py`` compares only the fields in
    # ``_BOUNDED_AGAINST_ITS_COLUMN``, so keep the others in step by hand.
    # Bounding the input is enough: no validator makes an accepted value longer.
    chat_id: str | None = Field(None, max_length=255)
    target_url: str | None = None
    webhook_header_name: str | None = Field(None, max_length=255)
    webhook_header_value: str | None = None
    email_recipients: str | None = None
    # Matches ``alert_destinations.email_from_address`` (``String(255)``).
    # The validator checks only the address part and keeps the display name.
    email_from_address: str | None = Field(None, max_length=255)
    email_subject_template: str | None = Field(None, max_length=500)
    jira_base_url: str | None = Field(None, max_length=255)
    jira_auth_email: str | None = Field(None, max_length=255)
    jira_api_token: str | None = None
    jira_project_key: str | None = Field(None, max_length=64)
    jira_issue_type: str | None = Field(None, max_length=64)
    linear_api_key: str | None = None
    linear_team_id: str | None = Field(None, max_length=64)
    linear_state_id: str | None = Field(None, max_length=64)
    # Equals the width of ``alert_destinations.linear_label_ids``. The limit of
    # 20 ids does not imply it: 20 ids of 64 characters join to 1299. Without
    # this bound such a list fails the Postgres insert.
    linear_label_ids: str | None = Field(None, max_length=1024)
    # PagerDuty Events API v2 routing key (encrypted at rest, max 64 chars) and
    # severity (``String(16)``).
    pagerduty_routing_key: str | None = None
    pagerduty_severity: str | None = Field(None, max_length=16)
    # Teams webhook URL. Only URL shape is checked here; target host checks run
    # in the service layer.
    teams_webhook_url: str | None = None

    @field_validator("delivery_schedule_cron")
    @classmethod
    def validate_delivery_schedule_cron(cls, value: str | None) -> str | None:
        return _normalize_cadence(value)

    @field_validator("type", mode="before")
    @classmethod
    def normalize_type(cls, value: object) -> str:
        return normalize_required_text(str(value), field_name="Destination type").lower()

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        return normalize_required_text(value, field_name="Destination name")

    @field_validator(*_SECRET_CHANNEL_FIELDS, "webhook_header_name", mode="before")
    @classmethod
    def normalize_optional_secret_fields(cls, value: str | None) -> str | None:
        return normalize_optional_secret(value)

    @field_validator("chat_id")
    @classmethod
    def normalize_chat_id(cls, value: str | None) -> str | None:
        # Treat blank as omitted so non-Telegram forms that send ``chat_id: ""``
        # still validate. ``validate_channel_config`` still requires it for Telegram.
        if value is None or not value.strip():
            return None
        return normalize_required_text(value, field_name="Telegram chat_id")

    @model_validator(mode="after")
    def validate_channel_config(self) -> AlertDestinationCreate:
        # A demo_sink has no fields of its own, so it may carry no field at all.
        if self.type == AlertDestinationType.demo_sink and any(
            getattr(self, name) is not None for name in CHANNEL_FIELD_BY_NAME
        ):
            raise ValueError(
                "A demo_sink destination is a local sink and must not carry "
                "any credentials or channel configuration"
            )
        for field in CHANNEL_FIELDS[self.type]:
            value = getattr(self, field.name)
            if not value and field.default is not None:
                value = field.default
            setattr(self, field.name, field.validate(value) or field.default)
        if self.type == AlertDestinationType.webhook and (self.webhook_header_name is None) != (
            self.webhook_header_value is None
        ):
            raise ValueError("Webhook header name and value must be provided together")
        return self


class AlertDestinationUpdate(BaseModel):
    # Matches ``alert_destinations.name`` (``String(255)``).
    name: str | None = Field(None, max_length=255)
    enabled: bool | None = None
    weekly_digest_enabled: bool | None = None
    plan_changes_enabled: bool | None = None
    # 5-field cron expression in the project's timezone. An explicit ``null``
    # switches the destination back to immediate delivery.
    delivery_schedule_cron: str | None = None
    webhook_url: str | None = None
    bot_token: str | None = None
    # Each ``max_length`` equals the width of its ``alert_destinations`` column.
    # Bounded columns without one here are capped only by their validator.
    # Loosening that validator lets an overlong value fail on Postgres with a 500.
    chat_id: str | None = Field(None, max_length=255)
    target_url: str | None = None
    webhook_header_name: str | None = Field(None, max_length=255)
    webhook_header_value: str | None = None
    email_recipients: str | None = None
    email_from_address: str | None = Field(None, max_length=255)
    email_subject_template: str | None = None
    # ``validate_secret_or_url`` runs in ``mode="before"``, so URL shape is
    # checked before this length bound.
    jira_base_url: str | None = Field(None, max_length=255)
    jira_auth_email: str | None = None
    jira_api_token: str | None = None
    jira_project_key: str | None = None
    jira_issue_type: str | None = None
    linear_api_key: str | None = None
    linear_team_id: str | None = None
    linear_state_id: str | None = None
    linear_label_ids: str | None = Field(None, max_length=1024)
    # Blank or ``None`` leaves stored secrets unchanged. ``None`` resets
    # ``pagerduty_severity`` to the default (``error``).
    pagerduty_routing_key: str | None = None
    pagerduty_severity: str | None = Field(None, max_length=16)
    teams_webhook_url: str | None = None

    @field_validator("delivery_schedule_cron")
    @classmethod
    def validate_delivery_schedule_cron(cls, value: str | None) -> str | None:
        return _normalize_cadence(value)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        # ``None`` passes through to cover ``str | None``; explicit nulls are
        # rejected by ``_reject_explicit_nulls``.
        if value is None:
            return None
        return normalize_required_text(value, field_name="Destination name")

    @field_validator(*_RAW_CHANNEL_FIELDS, mode="before")
    @classmethod
    def validate_secret_or_url(cls, value: str | None, info: ValidationInfo) -> str | None:
        field = CHANNEL_FIELD_BY_NAME[str(info.field_name)]
        # Blank is "not given": the stored value stays.
        if not field.optional:
            value = normalize_optional_secret(value)
        return None if value is None else field.validate(value)

    @field_validator(*_TEXT_CHANNEL_FIELDS)
    @classmethod
    def validate_text(cls, value: str | None, info: ValidationInfo) -> str | None:
        return (
            None if value is None else CHANNEL_FIELD_BY_NAME[str(info.field_name)].validate(value)
        )

    # Runs before every field validator above, so a null is named and refused
    # before ``update_destination`` can assign it.
    @model_validator(mode="before")
    @classmethod
    def _reject_explicit_nulls(cls, data: object) -> object:
        return reject_explicit_nulls(data, _not_null_fields(cls, AlertDestination))


class AlertDestinationResponse(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    type: AlertDestinationType
    name: str
    enabled: bool
    # Whether the weekly plan digest goes here as well as the alerts.
    weekly_digest_enabled: bool = True
    # Whether merged plan changes are posted here (Slack and webhook only).
    plan_changes_enabled: bool = False
    webhook_set: bool
    bot_token_set: bool
    chat_id: str | None
    target_url_set: bool
    webhook_header_name: str | None
    email_recipients: str | None
    email_from_address: str | None
    email_subject_template: str | None
    jira_base_url: str | None
    jira_auth_email: str | None
    jira_api_token_set: bool
    jira_project_key: str | None
    jira_issue_type: str | None
    linear_api_key_set: bool
    linear_team_id: str | None
    linear_state_id: str | None
    linear_label_ids: str | None
    # The routing key and the Teams URL are write-only secrets, reported only
    # as "is one on file" — the same contract as ``webhook_set``.
    pagerduty_routing_key_set: bool
    pagerduty_severity: str | None
    teams_webhook_set: bool
    # Digest cadence in ``project_timezone``. ``None`` means immediate delivery.
    # ``last_digest_at`` is the fire time of the last flushed window, or the
    # moment the cadence was set if no window was flushed since.
    # ``next_digest_at`` is the next scheduled fire time.
    delivery_schedule_cron: str | None = None
    project_timezone: str = "UTC"
    last_digest_at: datetime | None = None
    next_digest_at: datetime | None = None
    # Matched alerts currently held for the next scheduled digest.
    held_count: int = 0
    # True for ``demo_sink`` destinations that record deliveries locally without
    # outbound network calls.
    is_local: bool = False
    # Destination-wide totals deleted on cascade. ``incident_count`` is distinct
    # across rules, so it can be smaller than the sum of per-rule counts.
    delivery_count: int
    incident_count: int
    rules: list[AlertRuleResponse]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


# ``config``: our own validators refused a stored value; ``policy``: this
# project may not send outside (a demo); ``other``: nothing more specific fits.
DestinationTestErrorKind = Literal[
    "config", "policy", "dns", "timeout", "tls", "network", "http_status", "smtp", "other"
]


class AlertDestinationDraftTestRequest(BaseModel):
    """Draft destination settings to test before saving.

    Pass ``destination_id`` when editing so blank write-only secrets fall back
    to stored values. Missing fields return ``ok: false`` (``config``) instead
    of 422, while unsafe headers and identifiers are rejected.
    """

    destination_id: uuid.UUID | None = None
    type: AlertDestinationType
    name: str | None = Field(None, max_length=255)
    webhook_url: str | None = None
    bot_token: str | None = None
    chat_id: str | None = Field(None, max_length=255)
    target_url: str | None = None
    webhook_header_name: str | None = Field(None, max_length=255)
    webhook_header_value: str | None = None
    email_recipients: str | None = None
    email_from_address: str | None = Field(None, max_length=255)
    jira_base_url: str | None = Field(None, max_length=255)
    jira_auth_email: str | None = Field(None, max_length=255)
    jira_api_token: str | None = None
    jira_project_key: str | None = Field(None, max_length=64)
    jira_issue_type: str | None = Field(None, max_length=64)
    linear_api_key: str | None = None
    linear_team_id: str | None = Field(None, max_length=64)
    linear_state_id: str | None = Field(None, max_length=64)
    linear_label_ids: str | None = Field(None, max_length=1024)
    pagerduty_routing_key: str | None = None
    pagerduty_severity: str | None = Field(None, max_length=16)
    teams_webhook_url: str | None = None

    @field_validator("type", mode="before")
    @classmethod
    def normalize_type(cls, value: object) -> str:
        return normalize_required_text(str(value), field_name="Destination type").lower()

    @field_validator("name", *_REQUIRED_CHANNEL_FIELDS, mode="before")
    @classmethod
    def blank_is_absent(cls, value: str | None) -> str | None:
        # Blank is "not given", as on the create schema: the form sends every
        # input it holds, and an empty one is not a value to test with.
        return normalize_optional_secret(value)

    # ``check_fields`` off: a test has no subject template to send.
    @field_validator(*_OPTIONAL_CHANNEL_FIELDS, check_fields=False)
    @classmethod
    def validate_optional(cls, value: str | None, info: ValidationInfo) -> str | None:
        return CHANNEL_FIELD_BY_NAME[str(info.field_name)].validate(value)


class AlertDestinationTestResponse(BaseModel):
    """Result of a manual test send against an alert destination.

    Channel failures return HTTP 200 with ``ok: false`` and the error details so
    callers can distinguish channel rejections from server faults.
    """

    ok: bool
    # Always serialized (no default) so generated clients mark these keys required.
    error: str | None
    sent_at: datetime | None
    # Failure category when ``ok`` is false, with ``http_status`` set for
    # ``http_status`` errors. Both are ``None`` on success.
    error_kind: DestinationTestErrorKind | None = None
    http_status: int | None = None


class AlertDeliveryItemResponse(BaseModel):
    id: uuid.UUID
    delivery_id: uuid.UUID
    scope_type: MetricScopeType
    scope_ref: str
    scope_name: str
    event_type_id: uuid.UUID | None
    event_id: uuid.UUID | None
    bucket: datetime
    direction: AnomalyDirection
    actual_count: float
    expected_count: float
    absolute_delta: float
    # ``None`` when ``expected_count`` is 0 (no baseline), matching
    # ``payload_snapshot`` and webhook payloads. The DB column stays NOT NULL.
    percent_delta: float | None
    details_path: str | None
    monitoring_path: str | None
    drift_field: str | None
    drift_type: AlertDriftType | None
    sample_value: str | None
    # Incident handle for ``(scan_config, rule, scope_type, scope_ref, direction)``.
    # ``None`` only on rows written by older releases.
    correlation_group_id: uuid.UUID | None = None
    # When the collection scored these delivered numbers. ``None`` on older rows.
    detected_at: datetime | None = None
    # Prior sent deliveries and first send time for ``correlation_group_id`` when
    # this item was created. A first delivery has ``0`` and ``None``. Both are
    # ``None`` on older rows.
    group_prior_deliveries: int | None = None
    group_first_delivered_at: datetime | None = None
    # Digest window span. On digest rows, ``bucket`` is the peak bucket,
    # ``span_from`` and ``span_to`` bound the latest unbroken run,
    # ``anomalous_buckets`` counts all anomalous buckets, and ``episodes`` counts
    # separate runs. ``None`` on immediate deliveries and older rows.
    span_from: datetime | None = None
    span_to: datetime | None = None
    anomalous_buckets: int | None = None
    episodes: int | None = None
    # Filled by ``GET /alert-deliveries/{id}`` only. ``False`` when re-scoring
    # cleared the anomaly, or ``None`` for scopes without an anomaly series,
    # buckets past retention, or buckets now flagged in the opposite direction.
    still_flagged: bool | None = None

    model_config = {"from_attributes": True}

    @model_validator(mode="after")
    def blank_percent_delta_without_a_baseline(self) -> AlertDeliveryItemResponse:
        """Convert stored 0.0 to ``None`` when ``expected_count`` is 0.

        Enforced on the model so ORM reads cannot leak the placeholder float.
        """
        self.percent_delta = percent_delta_or_none(
            self.percent_delta if self.percent_delta is not None else 0.0,
            self.expected_count,
        )
        return self


class AlertDeliveryResponse(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    scan_config_id: uuid.UUID | None
    scan_job_id: uuid.UUID | None
    destination_id: uuid.UUID
    rule_id: uuid.UUID
    destination_name: str
    rule_name: str
    scan_name: str | None
    status: AlertDeliveryStatus
    channel: AlertDestinationType
    matched_count: int
    payload_snapshot: dict[str, object] | None
    error_message: str | None
    # True when the delivery was rendered + recorded locally by a ``demo_sink``
    # destination with no outbound network. ``is_local`` and ``is_simulated``
    # both track ``channel == demo_sink`` so the UI can badge the delivery as a
    # LOCAL SIMULATED send that never claims a real external success.
    is_local: bool = False
    is_simulated: bool = False
    created_at: datetime
    updated_at: datetime
    sent_at: datetime | None


class AlertDeliveryDetailResponse(AlertDeliveryResponse):
    items: list[AlertDeliveryItemResponse]
    # Owners emailed for this delivery, oldest first. Empty when owner
    # notifications are disabled or no affected scope has owners.
    owner_notifications: list[AlertOwnerNotificationResponse] = Field(default_factory=list)


class AlertDeliveryListResponse(BaseModel):
    items: list[AlertDeliveryResponse]
    total: int
    # Opaque keyset cursor for the next page, or ``None`` on the last page.
    # Always serialized (no default) so generated clients mark it required.
    next_cursor: str | None


class AlertInboxRuleRef(BaseModel):
    """Rule identifier and display name paired together for an inbox incident."""

    id: uuid.UUID
    name: str


class AlertInboxGroupResponse(BaseModel):
    correlation_group_id: uuid.UUID
    status: AlertInboxStatus
    # True while ``status == "muted"``. ``muted_until`` is cleared once the mute
    # lapses. Always serialized (no default).
    muted: bool
    muted_until: datetime | None = None
    note: str | None = None
    false_positive_count: int = 0
    item_count: int
    delivery_count: int
    latest_bucket: datetime
    latest_delivery_at: datetime
    # Earliest delivery among the rows read, which ``item_count``,
    # ``delivery_count`` and ``max_abs_percent_delta`` also cover. List and action
    # responses read the last ``INBOX_LOOKBACK_DAYS``, and ignore that window for
    # an incident with no rows in it. The single-group endpoint always ignores it.
    # ``INBOX_MAX_SOURCE_ITEMS`` caps every read, newest deliveries first.
    first_delivery_at: datetime
    direction: AnomalyDirection
    # Counts from the item with the newest bucket, the loudest one on a tie.
    # ``direction``, ``percent_delta`` and the scope fields describe the same item.
    actual_count: float
    expected_count: float
    # ``None`` when the newest item had ``expected_count == 0``.
    percent_delta: float | None
    # Largest absolute ``percent_delta`` among baselined rows in the group, or
    # ``None`` when no row has a baseline.
    max_abs_percent_delta: float | None
    # Scope of that same item, used for linking.
    scope_type: MetricScopeType
    scope_ref: str
    # Always serialized (no default) so generated clients mark it required.
    event_id: uuid.UUID | None
    # Distinct sorted scope types in the group. A group can span multiple types.
    scope_types: list[MetricScopeType]
    scope_names: list[str]
    destination_names: list[str]
    # Distinct sorted rule names for plain-text display. ``rules`` carries the
    # paired ids for linking.
    rule_names: list[str]
    # Rules behind this incident as ``(id, name)`` pairs, sorted by name.
    rules: list[AlertInboxRuleRef]
    scan_names: list[str]
    acted_at: datetime | None = None
    acted_by: uuid.UUID | None = None
    # Display name of ``acted_by``, or ``None`` if unset. Must not fall back to
    # email because every project member can read this endpoint. Always serialized.
    acted_by_name: str | None
    # Last move back to ``open`` and its reason (``manual``, ``new_firing``,
    # ``mute_expired``). ``None`` while the incident is not open, or when no
    # reopen was recorded. A system reopen leaves ``acted_at`` at the last human
    # action.
    reopened_at: datetime | None = None
    reopen_reason: str | None = None
    # Owners of the newest item's event type or catalog metric. Names only,
    # never email addresses, because every project member can read this payload.
    owners: list[AlertOwnerRef] = Field(default_factory=list)

    @model_validator(mode="after")
    def blank_percent_delta_without_a_baseline(self) -> AlertInboxGroupResponse:
        """Convert stored 0.0 to ``None`` when ``expected_count`` is 0.

        ``max_abs_percent_delta`` spans the whole group without a companion
        baseline here, so the service builder computes it over baselined rows.
        """
        self.percent_delta = percent_delta_or_none(
            self.percent_delta if self.percent_delta is not None else 0.0,
            self.expected_count,
        )
        return self


class AlertInboxStatusCounts(BaseModel):
    """Incidents per effective status over the whole window.

    Counted after the non-status filters and before the status one, so a chip
    reads what choosing it would list, without loading every page.
    """

    open: int = 0
    acknowledged: int = 0
    muted: int = 0
    resolved: int = 0
    false_positive: int = 0


class AlertInboxListResponse(BaseModel):
    items: list[AlertInboxGroupResponse]
    total: int
    status_counts: AlertInboxStatusCounts = Field(default_factory=AlertInboxStatusCounts)
    # Actual start instant when ``INBOX_MAX_SOURCE_ITEMS`` truncated the window
    # below ``INBOX_LOOKBACK_DAYS``, or ``None`` when the full window fit.
    # Always serialized (no default) so generated clients mark it required.
    window_truncated_at: datetime | None
    # Opaque keyset cursor for the next page, or ``None`` on the last page.
    next_cursor: str | None


class AlertInboxActionRequest(BaseModel):
    action: AlertInboxAction
    note: str | None = Field(None, max_length=2000)
    # ``None`` with ``action="mute"`` creates a mute that never expires on its own.
    # Passing a value with any other action is rejected.
    muted_until: datetime | None = None

    @model_validator(mode="after")
    def validate_action(self) -> Self:
        """Validate action-specific requirements on ``note`` and ``muted_until``.

        On the inbox, ``muted_until=None`` with ``action="mute"`` is an
        indefinite mute (unlike ``AlertRule``, where ``None`` means not muted).
        Do not unify this with ``MonitorMuteRequest.muted_until``.
        """
        # ``note`` requires the field to be present because the update skips
        # ``None``. An empty string is allowed to clear an existing note.
        if self.action == "note" and self.note is None:
            raise ValueError("note is required when action is note")
        # Reject past timestamps because mute expiry is evaluated on read.
        # Keep ``is not None`` so indefinite mutes stay allowed.
        if self.action == "mute" and self.muted_until is not None:
            # Store the normalized UTC instant so service writes and audit logs match.
            self.muted_until = require_future_instant(self.muted_until, field_name="muted_until")
        # Only ``mute`` stores this value, so reject a stray one instead of ignoring
        # it. ``note`` leaves a running mute as it is. The other actions clear it.
        if self.action != "mute" and self.muted_until is not None:
            raise ValueError("muted_until is only meaningful when action is mute")
        return self


class AlertInboxActionResponse(BaseModel):
    """Result of an inbox action, including the updated incident and tuning count.

    ``overrides_written`` is the number of scopes whose detection a ``false_positive``
    action tightened. ``0`` means none of the incident's scopes can be tuned. It is
    ``null`` for every other action, which never changes detection.
    """

    group: AlertInboxGroupResponse
    # Always serialized (no default) so generated clients mark it required.
    overrides_written: int | None


# Matches ``list_alert_inbox`` max page size (``le=200`` in ``api/v1/alerting.py``).
# Caps per-group state writes, card rebuilds, and audit entries in one request.
MAX_BULK_INBOX_ACTION_GROUPS = 200


class AlertInboxBulkActionRequest(AlertInboxActionRequest):
    """Apply one triage decision to multiple inbox incidents at once.

    Copies ``action``, ``note``, and ``muted_until`` onto each selected incident
    under the same validation rules as ``AlertInboxActionRequest``. The
    ``false_positive`` action is rejected in bulk.
    """

    correlation_group_ids: list[uuid.UUID] = Field(
        min_length=1, max_length=MAX_BULK_INBOX_ACTION_GROUPS
    )

    @model_validator(mode="after")
    def refuse_bulk_false_positive(self) -> Self:
        # Direction is part of the correlation key, so one scope's spike and drop
        # are separate incidents. Threshold tuning removes duplicate scopes only
        # within one incident, so a bulk ``false_positive`` would tighten one scope
        # twice for one decision. The inbox cannot undo that: the scope override
        # has to be deleted in Detection settings.
        if self.action == "false_positive":
            raise ValueError(
                "false_positive cannot be applied in bulk. Alert direction is part of the "
                "correlation key, so a single scope's spike and drop are two separate "
                "incidents here, and marking both would tighten that scope's detection "
                "thresholds twice for one decision. Mark false positives one incident at a "
                "time from the incident's own actions."
            )
        return self


class AlertInboxBulkActionResponse(BaseModel):
    """Updated incident cards for the incidents touched by a bulk inbox action."""

    # In request order with duplicates removed. An incident whose deliveries
    # were deleted after commit is omitted; match by ``correlation_group_id``.
    groups: list[AlertInboxGroupResponse]
    # Shared across every per-group audit entry written by this bulk call.
    batch_id: uuid.UUID
    # Always ``None`` because bulk ``false_positive`` is rejected. Always
    # serialized so clients share the ``AlertInboxActionResponse`` shape.
    overrides_written: int | None


class SimulatedRuleFiring(BaseModel):
    """One virtual delivery the rule would have triggered during the window."""

    anomaly_id: uuid.UUID
    scan_config_id: uuid.UUID | None = None
    scope_type: MetricScopeType
    scope_ref: str
    scope_name: str
    event_type_id: uuid.UUID | None
    event_id: uuid.UUID | None
    drift_field: str | None = None
    drift_type: AlertDriftType | None = None
    sample_value: str | None = None
    bucket: datetime
    # Start of the comparison window for release regressions (``bucket`` is the
    # end). ``None`` for other signal families.
    window_from: datetime | None = None
    direction: AnomalyDirection
    actual_count: float
    expected_count: float
    absolute_delta: float
    # Held as a float in Python for template rendering and nulled on JSON
    # serialization when ``expected_count`` is 0. See ``encode_percent_delta``.
    percent_delta: float
    rendered_item: str | None = None

    @classmethod
    def from_candidate(
        cls,
        candidate: AlertMatchCandidate,
        *,
        scope_name: str,
        bucket: datetime | None = None,
    ) -> SimulatedRuleFiring:
        """Build a firing from a matched ``AlertMatchCandidate``.

        The caller resolves ``scope_name`` (trimmed here) and may pass
        ``bucket`` to override the candidate's timestamp. Drift fields and
        ``window_from`` use ``getattr`` because ``MetricAnomaly`` omits them.
        """
        return cls(
            anomaly_id=candidate.id,
            scan_config_id=candidate.scan_config_id,
            scope_type=candidate.scope_type,
            scope_ref=candidate.scope_ref,
            scope_name=trim_scope_name(scope_name),
            event_type_id=candidate.event_type_id,
            event_id=candidate.event_id,
            drift_field=getattr(candidate, "drift_field", None),
            drift_type=getattr(candidate, "drift_type", None),
            sample_value=getattr(candidate, "sample_value", None),
            bucket=candidate.bucket if bucket is None else bucket,
            # Start of the release-regression comparison window (``bucket`` is the end).
            window_from=getattr(candidate, "window_from", None),
            direction=candidate.direction,
            actual_count=candidate.actual_count,
            expected_count=candidate.expected_count,
            absolute_delta=abs(candidate.actual_count - candidate.expected_count),
            percent_delta=percent_delta_of(candidate.actual_count, candidate.expected_count),
        )

    @field_serializer("percent_delta")
    def encode_percent_delta(self, value: float) -> float | None:
        """Serialize ``percent_delta`` as ``None`` when ``expected_count`` is 0.

        Kept as a serializer so ``render_firing_item`` still receives a float.
        Keep ``float | None`` so OpenAPI marks the field nullable.
        """
        return percent_delta_or_none(value, self.expected_count)


class AlertRuleSimulateResponse(BaseModel):
    rule_id: uuid.UUID
    rule_name: str
    days: int
    window_from: datetime
    window_to: datetime
    anomalies_considered: int
    matched_before_cooldown: int
    firings: list[SimulatedRuleFiring]
    noisy: bool
    # ``*_used`` is the value this replay applied: the override, else the unsaved
    # draft's value, else the saved one. ``*_saved`` is the value stored on the
    # rule.
    cooldown_minutes_used: int
    cooldown_minutes_saved: int
    min_percent_delta_used: float
    min_percent_delta_saved: float
    min_expected_count_used: float
    min_expected_count_saved: float
    # Project-level anomaly threshold (``DEFAULT_SIGMA_THRESHOLD`` if unset);
    # per-scope overrides can raise it further. Replay can only filter recorded
    # anomalies by raising ``sigma_threshold_used`` and leaves drift signals
    # untouched. Both stay nullable for backwards wire compatibility even though
    # the server always populates them.
    sigma_threshold_used: float | None
    sigma_threshold_saved: float | None
    rendered_message: str | None = None


class AlertScopeReadiness(BaseModel):
    """Project-wide availability of source data for drift alert scopes.

    Reports whether each drift scope can produce candidates in this project.
    """

    # False when main has no documented allowed values on an observed variable
    # and no open or snoozed ``VariableValueDrift`` from the last 30 days.
    # Working branches do not count until merged.
    variable_value_drift: bool
    # False when no scan configures ``distribution_drift_fields`` and no
    # ``DistributionDrift`` row in the ``significant`` band exists.
    distribution_drift: bool


class MonitorSummaryItem(BaseModel):
    """One alert rule rolled up into a single monitor status."""

    rule_id: uuid.UUID
    rule_name: str
    destination_id: uuid.UUID
    destination_name: str
    destination_type: str
    enabled: bool
    status: Literal["firing", "warning", "healthy"]
    active_scope_count: int
    firing_scope_count: int
    # Always serialized (no defaults) so generated clients match
    # ``AlertRuleResponse`` and mark these keys required.
    last_anomaly_at: datetime | None
    last_notified_at: datetime | None
    # Trigger settings summary for list rendering.
    confirm_hourly_anomalies: bool
    notify_on_spike: bool
    notify_on_drop: bool
    min_percent_delta: float
    min_expected_count: float
    cooldown_minutes: int
    # ``muted`` is true while ``muted_until`` is in the future.
    muted: bool
    muted_until: datetime | None


class MonitorsSummaryResponse(BaseModel):
    monitors: list[MonitorSummaryItem]
    firing_count: int
    warning_count: int
    healthy_count: int
    total: int
    # Project-wide readiness on the envelope rather than repeated per monitor.
    scope_readiness: AlertScopeReadiness


class MonitorFiringScope(BaseModel):
    """One currently firing scope on a monitor.

    Selected with the same horizon as ``firing_scope_count``. ``scope_name``,
    ``event_id`` and ``direction`` are ``null`` until a delivery notifies this
    scope, for example while a cooldown or a mute holds the first message back.
    """

    scan_config_id: uuid.UUID | None
    scope_type: MetricScopeType
    scope_ref: str
    scope_name: str | None
    event_id: uuid.UUID | None
    direction: AnomalyDirection | None
    last_anomaly_bucket: datetime
    last_notified_at: datetime | None


class MonitorDetailResponse(MonitorSummaryItem):
    """A single monitor with the extra context a drill-in detail view needs."""

    # Raw flags whose logical AND produces ``enabled``.
    rule_enabled: bool
    destination_enabled: bool
    # Scan binding for this rule (``None`` means all project scans). Unlike
    # ``scope_readiness``, these are rule-scoped; ``scan_name`` is ``None``
    # exactly when ``scan_config_id`` is ``None``.
    scan_config_id: uuid.UUID | None
    scan_name: str | None
    # Signal kinds this monitor subscribes to.
    include_project_total: bool
    include_event_types: bool
    include_events: bool
    include_schema_drifts: bool
    include_distribution_drifts: bool
    include_variable_value_drifts: bool
    include_release_regressions: bool
    include_metrics: bool
    include_source_freshness: bool
    include_lifecycle: bool
    include_property_drifts: bool
    # Lifetime delivery stats matching ``AlertRuleResponse`` (always serialized).
    total_deliveries: int
    last_delivery_at: datetime | None
    last_delivery_status: AlertDeliveryStatus | None
    # Scopes counted in ``firing_scope_count``, newest anomaly first.
    firing_scopes: list[MonitorFiringScope]
    # Project-wide readiness matching ``MonitorsSummaryResponse``, not narrowed
    # by ``scan_config_id``.
    scope_readiness: AlertScopeReadiness


class MonitorMuteRequest(BaseModel):
    # Timed mute only: must be a future timestamp and non-null. On
    # ``AlertRule``, ``None`` means not muted (unlike inbox mutes); use
    # ``enabled`` to disable a rule permanently.
    muted_until: datetime

    @field_validator("muted_until")
    @classmethod
    def normalize_datetime(cls, value: datetime) -> datetime:
        """Interpret naive timestamps as UTC before comparing to ``now(UTC)``.

        Coercing instead of rejecting keeps naive ISO callers working and ensures
        audit logs store an explicit UTC instant.
        """
        return to_utc(value)
