import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    ValidationInfo,
    computed_field,
    field_validator,
    model_validator,
)

from tripl.core.adapters.measure_validator import validate_select_sql_safety
from tripl.core.bucketing import to_utc
from tripl.core.intervals import get_interval
from tripl.core.json_string_columns import (
    check_json_string_columns_roles,
    normalize_json_string_columns,
)
from tripl.core.safe_regex import PatternError, compile_pattern
from tripl.core.scan_setup_preset import ScanSetupPreset, apply_setup_preset
from tripl.json_paths import (
    MAX_PROPERTY_FIELDS,
    normalize_json_value_paths,
    split_property_field,
)
from tripl.models.domain_enums import ScanInterval
from tripl.models.scan_job import ScanJobStatus
from tripl.schemas.integers import INT32_MAX
from tripl.schemas.not_null_update import reject_explicit_nulls


class EventGroupCondition(BaseModel):
    field: str = Field(min_length=1, max_length=255)
    pattern: str = Field(min_length=1, max_length=500)

    @field_validator("field", "pattern")
    @classmethod
    def strip_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("value cannot be blank")
        return stripped

    @field_validator("pattern")
    @classmethod
    def validate_regex(cls, value: str) -> str:
        try:
            compile_pattern(value)
        except PatternError as exc:
            raise ValueError(f"invalid regex pattern: {exc}") from exc
        return value


class EventGroupRule(BaseModel):
    name: str = Field(min_length=1, max_length=500)
    condition_logic: Literal["all", "any"] = "all"
    conditions: list[EventGroupCondition] = Field(min_length=1, max_length=20)

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("name cannot be blank")
        return stripped


def check_scalar_columns_unreserved(
    *,
    metric_breakdown_columns: list[str],
    distribution_drift_fields: list[str],
    event_type_column: str | None,
    time_column: str | None,
    app_version_column: str | None = None,
    platform_column: str | None = None,
) -> None:
    """Reject breakdown or drift columns that overlap reserved scan roles.

    Shared by ``ScanConfigCreate`` and scan update validation (raises
    ``ValueError`` for 422). ``app_version_column`` and ``platform_column`` are
    collected on dedicated paths and cannot double as generic breakdown fields.
    """
    reserved = {
        column
        for column in (event_type_column, time_column, app_version_column, platform_column)
        if column
    }
    if set(metric_breakdown_columns) & reserved:
        raise ValueError(
            "metric_breakdown_columns cannot include event_type_column, time_column, "
            "app_version_column or platform_column"
        )
    if set(distribution_drift_fields) & reserved:
        raise ValueError(
            "distribution_drift_fields cannot include event_type_column, time_column, "
            "app_version_column or platform_column"
        )
    other_roles = {
        column for column in (event_type_column, time_column, app_version_column) if column
    }
    if platform_column and platform_column in other_roles:
        raise ValueError(
            "platform_column cannot also be event_type_column, time_column or app_version_column"
        )


def check_replay_chunk_against_interval(
    *,
    interval: str | None,
    replay_chunk_interval: str | None,
) -> None:
    """A replay chunk cannot be finer than the collection interval (you can't
    split a window below one bucket). NULL chunk means "no split" and is allowed
    regardless of interval."""
    if replay_chunk_interval is None:
        return
    if interval is None:
        raise ValueError("replay_chunk_interval requires a collection interval")
    if get_interval(replay_chunk_interval).delta < get_interval(interval).delta:
        raise ValueError("replay_chunk_interval must be greater than or equal to interval")


def validate_prerelease_pattern(value: str | None) -> str | None:
    if value is not None:
        try:
            compile_pattern(value)
        except PatternError as exc:
            raise ValueError(f"invalid prerelease pattern: {exc}") from exc
    return value


def _apply_preset_to_model(model: BaseModel) -> None:
    """Run ``apply_setup_preset`` on a create/dry-run payload, in place.

    ``model_fields_set`` is what the caller sent: a default is never a conflict.
    """
    derived = apply_setup_preset(model.model_dump(), explicit=model.model_fields_set)
    for key, value in derived.items():
        setattr(model, key, value)


def _normalize_scalar_columns(value: list[str], info: ValidationInfo) -> list[str]:
    """Trim and deduplicate breakdown or distribution-drift column selections.

    Entries may be scalar columns or ``<json_column>.<path>`` properties.
    Properties must satisfy the path grammar and are capped at
    ``MAX_PROPERTY_FIELDS`` because each parses JSON per row.
    """
    normalized: list[str] = []
    seen: set[str] = set()
    properties = 0
    for item in value:
        column = item.strip()
        if not column:
            continue
        try:
            is_property = split_property_field(column) is not None
        except ValueError as exc:
            raise ValueError(f"{info.field_name}: {exc}") from exc
        if column in seen:
            continue
        if is_property:
            properties += 1
            if properties > MAX_PROPERTY_FIELDS:
                raise ValueError(
                    f"{info.field_name} can list at most {MAX_PROPERTY_FIELDS} properties"
                )
        normalized.append(column)
        seen.add(column)
    return normalized


def _normalize_json_value_paths(value: list[str]) -> list[str]:
    normalized = normalize_json_value_paths(value)
    if set(value) - set(normalized):
        raise ValueError("json_value_paths must use <json_column>.<nested.path> format")
    return normalized


# The request fields of every scan body: create, patch, preview and dry run.
# ``SafeSelect`` is the one gate free-text SQL passes before it runs against a
# stored credential.
SafeSelect = Annotated[str, Field(min_length=1), AfterValidator(validate_select_sql_safety)]
JsonValuePaths = Annotated[list[str], AfterValidator(_normalize_json_value_paths)]
JsonStringColumns = Annotated[list[str], AfterValidator(normalize_json_string_columns)]
ScalarColumns = Annotated[list[str], AfterValidator(_normalize_scalar_columns)]


class ScanConfigCreate(BaseModel):
    data_source_id: uuid.UUID
    event_type_id: uuid.UUID | None = None
    name: str = Field(min_length=1, max_length=255)
    base_query: SafeSelect
    event_type_column: str | None = Field(None, max_length=255)
    time_column: str | None = Field(None, max_length=255)
    # Matches ``scan_configs.event_name_format`` (``String(500)``).
    event_name_format: str | None = Field(None, max_length=500)
    json_value_paths: JsonValuePaths = Field(default_factory=list)
    event_group_rules: list[EventGroupRule] = Field(default_factory=list)
    # "event_properties": names come from ``event_name_column`` and every key of
    # ``properties_column`` is catalogued as a property; the name format, JSON
    # value paths, Event name column and group rules are derived
    # (``core.scan_setup_preset``). "custom": everything as sent.
    setup_preset: ScanSetupPreset = "custom"
    event_name_column: str | None = Field(default=None, min_length=1, max_length=255)
    properties_column: str | None = Field(default=None, min_length=1, max_length=255)
    # String (ClickHouse) / STRING (BigQuery) columns to parse as JSON, so their
    # keys become properties like a JSON column's (``core.json_string_columns``).
    json_string_columns: JsonStringColumns = Field(default_factory=list)
    metric_breakdown_columns: ScalarColumns = Field(default_factory=list)
    metric_breakdown_values_limit: int | None = Field(default=None, ge=1, le=INT32_MAX)
    distribution_drift_fields: ScalarColumns = Field(default_factory=list)
    cardinality_threshold: int = Field(default=100, ge=1, le=INT32_MAX)
    interval: ScanInterval | None = None
    replay_chunk_interval: ScanInterval | None = None
    scan_lookback_hours: int | None = Field(default=None, ge=1, le=INT32_MAX)
    # True: an identity no catalog event answers to becomes a new in_review
    # event. False: no event is added (event types and fields still are) and
    # the identity lands in the reconciliation inbox as a shadow candidate.
    auto_create_events: bool = True
    scan_row_limit: int | None = Field(default=None, ge=1, le=INT32_MAX)
    metrics_row_limit: int | None = Field(default=None, ge=1, le=INT32_MAX)
    app_version_column: str | None = Field(default=None, min_length=1, max_length=255)
    app_version_prerelease_pattern: str | None = Field(default=None, min_length=1, max_length=255)
    app_version_active_share_min: float | None = Field(default=None, gt=0.0, lt=1.0)
    platform_column: str | None = Field(default=None, min_length=1, max_length=255)

    _validate_prerelease_pattern = field_validator("app_version_prerelease_pattern")(
        validate_prerelease_pattern
    )

    @model_validator(mode="after")
    def validate_monitoring_selection(self) -> ScanConfigCreate:
        # First: the preset decides the event name column checked below.
        _apply_preset_to_model(self)
        check_scalar_columns_unreserved(
            metric_breakdown_columns=self.metric_breakdown_columns,
            distribution_drift_fields=self.distribution_drift_fields,
            event_type_column=self.event_type_column,
            time_column=self.time_column,
            app_version_column=self.app_version_column,
            platform_column=self.platform_column,
        )
        check_json_string_columns_roles(
            self.json_string_columns,
            event_type_column=self.event_type_column,
            time_column=self.time_column,
            app_version_column=self.app_version_column,
            platform_column=self.platform_column,
            event_name_column=self.event_name_column,
            metric_breakdown_columns=self.metric_breakdown_columns,
            distribution_drift_fields=self.distribution_drift_fields,
        )
        check_replay_chunk_against_interval(
            interval=self.interval,
            replay_chunk_interval=self.replay_chunk_interval,
        )
        return self


# NOT NULL ``ScanConfig`` columns where explicit ``null`` in PATCH must 422
# (see ``schemas/not_null_update``). The JSON list columns default to ``[]``
# and reject ``null``. Every other field clears on ``null``, except
# ``auto_create_events``: its column is NOT NULL too, and
# ``scan_service.update_scan_config`` ignores a ``null`` for it.
_SCAN_CONFIG_NOT_NULL_UPDATE_FIELDS = frozenset(
    {
        "name",
        "base_query",
        "json_value_paths",
        "event_group_rules",
        "setup_preset",
        "json_string_columns",
        "metric_breakdown_columns",
        "distribution_drift_fields",
        "cardinality_threshold",
    }
)


class ScanConfigUpdate(BaseModel):
    event_type_id: uuid.UUID | None = None
    name: str | None = Field(None, min_length=1, max_length=255)
    base_query: SafeSelect | None = None
    event_type_column: str | None = Field(None, max_length=255)
    time_column: str | None = Field(None, max_length=255)
    # Same bound as on create: the PATCH writes the same column.
    event_name_format: str | None = Field(None, max_length=500)
    json_value_paths: JsonValuePaths | None = None
    event_group_rules: list[EventGroupRule] | None = None
    # Checked by ``scan_service.update_scan_config`` on the merged config.
    setup_preset: ScanSetupPreset | None = None
    event_name_column: str | None = Field(default=None, max_length=255)
    properties_column: str | None = Field(default=None, max_length=255)
    json_string_columns: JsonStringColumns | None = None
    metric_breakdown_columns: ScalarColumns | None = None
    metric_breakdown_values_limit: int | None = Field(default=None, ge=1, le=INT32_MAX)
    distribution_drift_fields: ScalarColumns | None = None
    cardinality_threshold: int | None = Field(None, ge=1, le=INT32_MAX)
    interval: ScanInterval | None = None
    replay_chunk_interval: ScanInterval | None = None
    scan_lookback_hours: int | None = Field(default=None, ge=1, le=INT32_MAX)
    auto_create_events: bool | None = None
    scan_row_limit: int | None = Field(default=None, ge=1, le=INT32_MAX)
    metrics_row_limit: int | None = Field(default=None, ge=1, le=INT32_MAX)
    app_version_column: str | None = Field(default=None, max_length=255)
    app_version_prerelease_pattern: str | None = Field(default=None, max_length=255)
    app_version_active_share_min: float | None = Field(default=None, gt=0.0, lt=1.0)
    platform_column: str | None = Field(default=None, max_length=255)

    _validate_prerelease_pattern = field_validator("app_version_prerelease_pattern")(
        validate_prerelease_pattern
    )

    @model_validator(mode="before")
    @classmethod
    def _reject_explicit_nulls(cls, data: object) -> object:
        return reject_explicit_nulls(data, _SCAN_CONFIG_NOT_NULL_UPDATE_FIELDS)


SourceFreshnessStatus = Literal["fresh", "late", "overdue", "unknown"]


class SourceFreshness(BaseModel):
    """Computed freshness of a scan's source data.

    ``late``: the newest event is at least three intervals old, or two when the
    project's settling wait is 0. ``overdue``: the last completed collection is over
    two intervals old (wins over ``late``). ``unknown``: no interval or time column, or
    no events yet. ``lag_seconds`` is the age of ``last_event_at``. ``expected_by`` is
    when the scan turns ``late`` without newer events.
    """

    status: SourceFreshnessStatus
    lag_seconds: int | None = None
    last_event_at: datetime | None = None
    last_collection_at: datetime | None = None
    expected_by: datetime | None = None


class SourceFreshnessItem(BaseModel):
    """One scan config's freshness, for Overview and data-source cards."""

    id: uuid.UUID
    name: str
    data_source_id: uuid.UUID
    freshness: SourceFreshness


class ScanConfigResponse(BaseModel):
    id: uuid.UUID
    data_source_id: uuid.UUID
    project_id: uuid.UUID
    event_type_id: uuid.UUID | None
    name: str
    base_query: str
    event_type_column: str | None
    time_column: str | None
    event_name_format: str | None
    json_value_paths: list[str]
    event_group_rules: list[EventGroupRule]
    setup_preset: ScanSetupPreset = "custom"
    event_name_column: str | None = None
    properties_column: str | None = None
    json_string_columns: list[str] = Field(default_factory=list)
    metric_breakdown_columns: list[str]
    metric_breakdown_values_limit: int | None
    distribution_drift_fields: list[str]
    cardinality_threshold: int
    interval: ScanInterval | None
    replay_chunk_interval: ScanInterval | None
    scan_lookback_hours: int | None
    auto_create_events: bool
    scan_row_limit: int | None
    metrics_row_limit: int | None
    app_version_column: str | None
    app_version_prerelease_pattern: str | None
    app_version_active_share_min: float | None
    platform_column: str | None
    last_event_at: datetime | None = None
    last_collection_at: datetime | None = None
    # Filled by ``scan_config_service`` (it needs the project's settling window),
    # so build responses through ``scan_config_service.scan_config_response(s)``
    # rather than ``model_validate(config)`` on its own.
    freshness: SourceFreshness
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}

    @computed_field  # type: ignore[prop-decorator]
    @property
    def monitoring_enabled(self) -> bool:
        """Whether the scan has a collection interval.

        Scheduled metrics collection also needs ``time_column``.
        """
        return self.interval is not None


class ScanConfigDetailResponse(ScanConfigResponse):
    """One scan config with its metrics schedule.

    ``last_metrics_run_at`` is when the latest scheduled metrics collection completed,
    or ``None`` before the first one. ``next_metrics_run_at`` is the earliest time the
    next one is due (the current time when already due), or ``None`` without an
    interval or time column.
    """

    last_metrics_run_at: datetime | None = None
    next_metrics_run_at: datetime | None = None


class ScanPreviewColumnResponse(BaseModel):
    name: str
    type_name: str
    is_nullable: bool


class ScanPreviewJsonPathResponse(BaseModel):
    full_path: str
    path: str
    sample_values: list[str]


class ScanPreviewJsonColumnResponse(BaseModel):
    column: str
    paths: list[ScanPreviewJsonPathResponse]


class ScanConfigPreviewRequest(BaseModel):
    data_source_id: uuid.UUID
    base_query: SafeSelect
    limit: int = Field(default=10, ge=1, le=50)
    json_value_paths: JsonValuePaths = Field(default_factory=list)
    time_column: str | None = Field(default=None, min_length=1, max_length=255)
    scan_lookback_hours: int | None = Field(default=None, ge=1, le=INT32_MAX)
    # When true, run the slow JSON path discovery instead of the fast preview.
    include_json_paths: bool = False
    # The "event + properties" preset's columns. With both, the fast preview
    # also returns ``event_properties``: what the sample rows would yield.
    event_name_column: str | None = Field(default=None, min_length=1, max_length=255)
    properties_column: str | None = Field(default=None, min_length=1, max_length=255)
    # The draft's String columns to parse as JSON: the preview reads the source
    # the way the saved scan will, so their keys are discovered too.
    json_string_columns: JsonStringColumns = Field(default_factory=list)


class ScanPreviewEventProperty(BaseModel):
    """One key of the properties column, as the preview's sample rows carry it."""

    path: str
    # Share of this event's sample rows that carried the key.
    presence: float
    # ``core.property_schema.infer_property_type`` over the sampled values; None
    # when the kinds disagree or nothing typed was seen.
    type: str | None
    sample_values: list[str]


class ScanPreviewEvent(BaseModel):
    name: str
    sample_rows: int
    properties: list[ScanPreviewEventProperty]


class ScanPreviewEventProperties(BaseModel):
    """What the "event + properties" preset yields from the preview's sample.

    A sample, never a census: an event or key absent here may still exist. The
    dry run answers for the lookback window.
    """

    event_name_column: str
    properties_column: str
    sample_rows: int
    events: list[ScanPreviewEvent]
    # Why nothing could be summarised (a missing or non-JSON column), or None.
    error: str | None = None


class ScanConfigPreviewResponse(BaseModel):
    columns: list[ScanPreviewColumnResponse]
    rows: list[dict[str, object]]
    json_columns: list[ScanPreviewJsonColumnResponse]
    event_properties: ScanPreviewEventProperties | None = None


class ScanDryRunRequest(BaseModel):
    """Request to preview what events and fields a scan would create.

    Provide either ``scan_config_id`` (ignores draft fields) or a draft with
    ``data_source_id`` and ``base_query``.
    """

    scan_config_id: uuid.UUID | None = None
    data_source_id: uuid.UUID | None = None
    base_query: SafeSelect | None = None
    event_type_id: uuid.UUID | None = None
    event_type_column: str | None = Field(None, max_length=255)
    time_column: str | None = Field(None, max_length=255)
    # Same bound again: a dry run stores the draft it was asked about, and
    # ``scan_dry_run_jobs.event_name_format`` is String(500) like the real one.
    event_name_format: str | None = Field(None, max_length=500)
    event_group_rules: list[EventGroupRule] = Field(default_factory=list)
    json_value_paths: JsonValuePaths = Field(default_factory=list)
    setup_preset: ScanSetupPreset = "custom"
    event_name_column: str | None = Field(default=None, min_length=1, max_length=255)
    properties_column: str | None = Field(default=None, min_length=1, max_length=255)
    json_string_columns: JsonStringColumns = Field(default_factory=list)
    cardinality_threshold: int = Field(default=100, ge=1, le=INT32_MAX)
    app_version_column: str | None = Field(default=None, min_length=1, max_length=255)
    platform_column: str | None = Field(default=None, min_length=1, max_length=255)
    scan_lookback_hours: int | None = Field(default=None, ge=1, le=INT32_MAX)
    # The draft's answer to "unplanned events: catalog or inbox?", so the dry run
    # can say when its "new" events would not be created.
    auto_create_events: bool = True
    # How many breakdown combinations the dry-run may examine. Bounded at both
    # ends: below 100 the answer is noise, above 20000 it is a production scan.
    sample_row_limit: int = Field(default=5000, ge=100, le=20000)

    @model_validator(mode="after")
    def validate_target(self) -> ScanDryRunRequest:
        if self.scan_config_id is not None:
            return self
        if self.data_source_id is None or not self.base_query:
            raise ValueError(
                "either scan_config_id, or both data_source_id and base_query, must be provided"
            )
        _apply_preset_to_model(self)
        check_json_string_columns_roles(
            self.json_string_columns,
            event_type_column=self.event_type_column,
            time_column=self.time_column,
            app_version_column=self.app_version_column,
            platform_column=self.platform_column,
            event_name_column=self.event_name_column,
        )
        # The preset names its events itself, and files them under the chosen
        # event type or the one it creates.
        if self.setup_preset == "event_properties":
            return self
        # Reject drafts that name neither an event type nor a type column so
        # callers get a 422 before any warehouse query runs.
        if self.event_type_id is None and not self.event_type_column:
            # Message uses UI control names, matching ``_errors.NO_EVENT_NAMING_MSG``.
            raise ValueError(
                "set either Event type or Event name column, so the preview "
                "knows how this scan names its events"
            )
        return self


class ScanDryRunEvent(BaseModel):
    """One event a scan would produce, keyed by ``(event_type, source_name)``.

    Two event types sharing the same name produce separate rows. ``status`` is
    ``new`` or ``existing``; rule-grouped events also set ``grouped_by_rule``.
    """

    name: str
    source_name: str
    # Group value on grouped scans, or the selected event type's name.
    event_type: str
    approx_row_count: int
    share_of_sample: float
    # ``new`` or ``existing``; grouping is tracked separately in ``grouped_by_rule``.
    status: Literal["new", "existing"]
    grouped_by_rule: str | None = None
    count_confidence: Literal["exact", "sampled"]


class ScanDryRunField(BaseModel):
    """A field a scan would add to the plan (inferred only as ``json`` or ``string``)."""

    name: str
    type: Literal["json", "string"]
    status: Literal["new", "exists"]
    event_type: str


class ScanDryRunTemplatedColumn(BaseModel):
    """A column collapsed into a ``${column}`` template by the cardinality rule.

    Surfaced so the user can see WHY they got 3 events instead of 3000 — it is a
    step function of a threshold they are editing in the same form, not a
    property of their data.
    """

    column: str
    distinct_values: int
    threshold: int


class ScanDryRunDuplicateOf(BaseModel):
    event_id: uuid.UUID
    name: str
    score: float
    status: str


class ScanDryRunNameWarning(BaseModel):
    """Best-effort warning about event names a scan would create.

    ``combinatorial_explosion`` flags over 50 new names differing in one slot
    (``pattern`` marks that slot with ``*``). ``duplicate`` flags a new name
    similar to an existing event in ``duplicate_of``.
    """

    code: Literal["combinatorial_explosion", "duplicate"]
    event_type: str
    message: str
    count: int | None = None
    slot: int | None = None
    slot_label: str | None = None
    pattern: str | None = None
    samples: list[str] = Field(default_factory=list)
    name: str | None = None
    duplicate_of: ScanDryRunDuplicateOf | None = None


class ScanDryRunResponse(BaseModel):
    """Preview of what a scan would create within its lookback, sample, and event cap.

    Bounded by ``window_from``/``window_to``, ``sample_is_complete`` (when
    false, counts are lower bounds), and ``max_events_reached`` (same cap as a
    real scan). Use ``share_of_sample`` rather than extrapolating totals.
    """

    window_from: datetime | None = None
    window_to: datetime | None = None
    # Warehouse rows the examined combinations cover (the sum of each row's
    # ``_cnt``), NOT the number of combinations — that is
    # ``breakdown_combinations``.
    sampled_rows: int = 0
    sample_row_limit: int = 0
    sample_is_complete: bool = True
    breakdown_combinations: int = 0
    events: list[ScanDryRunEvent] = Field(default_factory=list)
    events_truncated: bool = False
    max_events_reached: bool = False
    fields: list[ScanDryRunField] = Field(default_factory=list)
    templated_columns: list[ScanDryRunTemplatedColumn] = Field(default_factory=list)
    reserved_columns: list[str] = Field(default_factory=list)
    unmapped_columns: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    # Name-format failures land here instead of failing the job, so the caller
    # sees them together with the rest of the preview.
    errors: list[str] = Field(default_factory=list)
    name_warnings: list[ScanDryRunNameWarning] = Field(default_factory=list)


class ScanDryRunJobResponse(BaseModel):
    id: uuid.UUID
    status: ScanJobStatus
    started_at: datetime | None
    completed_at: datetime | None
    # Typed, unlike ``ScanPreviewJobResponse``'s bare dict: the payload is the
    # whole point of the endpoint, and typing it here is what puts
    # ``ScanDryRunResponse`` in the OpenAPI components so the frontend codegens
    # the shape instead of hand-copying it. Null while pending/running or on
    # failure.
    result_summary: ScanDryRunResponse | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ScanMetricsReplayRequest(BaseModel):
    time_from: datetime
    time_to: datetime

    @field_validator("time_from", "time_to")
    @classmethod
    def normalize_datetime(cls, value: datetime) -> datetime:
        return to_utc(value)

    @model_validator(mode="after")
    def validate_window(self) -> ScanMetricsReplayRequest:
        if self.time_from >= self.time_to:
            raise ValueError("time_from must be earlier than time_to")
        return self
