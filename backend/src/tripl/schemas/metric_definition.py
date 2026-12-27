from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from tripl.core.adapters.measure_validator import (
    validate_identifier,
    validate_select_sql,
    validate_select_sql_safety,
    validate_sql_fragment,
)
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricStatus,
    ScanInterval,
)
from tripl.schemas.event_metric import MetricSignalResponse
from tripl.schemas.integers import INT32_MAX, Int32
from tripl.schemas.not_null_update import reject_explicit_nulls
from tripl.schemas.scan_config import check_replay_chunk_against_interval


def _validate_optional_identifier(value: str | None) -> str | None:
    """Run ``validate_identifier`` on a non-None identifier-class field.

    Identifier-class fields flow into warehouse SQL with no bound parameters, so
    the schema boundary is the only gate. ``None`` (the field is absent) is left
    untouched; any provided value must pass the allowlist regex or raise.
    """
    return value if value is None else validate_identifier(value)


def _normalise_breakdown_columns(value: list[str]) -> list[str]:
    """Validate catalog breakdown columns and deduplicate while preserving order.

    Deduplication is required: duplicate columns emit duplicate rows in one
    ``INSERT ... ON CONFLICT DO UPDATE`` chunk, which PostgreSQL rejects.
    """
    columns: list[str] = []
    seen: set[str] = set()
    for item in value:
        column = validate_identifier(item)
        if column in seen:
            continue
        seen.add(column)
        columns.append(column)
    return columns


def _validate_row_filter_names(value: list[str]) -> list[str]:
    """Validate and deduplicate named row-filter labels (membership checked in service).

    Raises ``ValueError`` on empty or over-255-character names.
    """
    names: list[str] = []
    for raw in value:
        if not raw or not raw.strip():
            raise ValueError("row_filters entries must be non-empty")
        if len(raw) > 255:
            raise ValueError("row_filters entries must be at most 255 characters")
        if raw not in names:
            names.append(raw)
    return names


def _validate_optional_filter_sql(value: str | None) -> str | None:
    """Validate a ``filter_sql`` WHERE fragment with ``validate_sql_fragment``.

    Rejects empty strings, comments, ``;``, DDL/DML, ``UNION``, and subqueries.
    ``None`` passes through unchanged.
    """
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        raise ValueError("filter_sql must not be empty")
    return validate_sql_fragment(stripped)


# Aggregations that operate on a measure column. ``count`` is the only one that
# does not — it counts rows and needs no column.
_AGGREGATIONS_REQUIRING_MEASURE = frozenset(
    {
        MetricAggregation.sum,
        MetricAggregation.avg,
        MetricAggregation.min,
        MetricAggregation.max,
    }
)

# Compositions a ``fact`` metric supports. ``per_distinct_user`` is an
# event_composition-only operator and is rejected for ``fact``.
_FACT_COMPOSITIONS = frozenset({MetricComposition.single, MetricComposition.ratio})

FactConditionOperator = Literal[
    "eq",
    "ne",
    "gt",
    "gte",
    "lt",
    "lte",
    "contains",
    "not_contains",
    "like",
    "not_like",
    "in",
    "not_in",
    "is_null",
    "is_not_null",
    "is_true",
    "is_false",
]
FactConditionString = Annotated[str, Field(max_length=4096)]
FactConditionScalar = FactConditionString | int | float | bool
FactConditionList = Annotated[list[FactConditionScalar], Field(max_length=100)]
FactConditionValue = FactConditionScalar | FactConditionList | None

_CONDITION_VALUELESS_OPERATORS = frozenset({"is_null", "is_not_null", "is_true", "is_false"})
_CONDITION_MULTI_VALUE_OPERATORS = frozenset({"in", "not_in"})


def _validate_fact_operand_columns(
    *,
    aggregation: MetricAggregation,
    measure_column: str | None,
    distinct_column: str | None,
    role: str,
) -> None:
    """Enforce the per-aggregation column requirements of one fact operand.

    ``count`` needs no column; ``sum``/``avg``/``min``/``max`` REQUIRE a
    ``measure_column``; ``count_distinct`` REQUIRES a ``distinct_column``. Raises
    ``ValueError`` (English) naming the operand role on any violation.
    """
    if aggregation in _AGGREGATIONS_REQUIRING_MEASURE and not measure_column:
        msg = f"{role}: measure_column is required for aggregation '{aggregation.value}'"
        raise ValueError(msg)
    if aggregation is MetricAggregation.count_distinct and not distinct_column:
        msg = f"{role}: distinct_column is required for aggregation 'count_distinct'"
        raise ValueError(msg)


class FactCondition(BaseModel):
    """One visual fact-row condition compiled into an ANDed SQL filter."""

    model_config = ConfigDict(extra="forbid")

    column: str = Field(min_length=1, max_length=255)
    operator: FactConditionOperator
    value: FactConditionValue = None

    @field_validator("column")
    @classmethod
    def _check_column(cls, value: str) -> str:
        return validate_identifier(value)

    @model_validator(mode="after")
    def validate_condition(self) -> FactCondition:
        if self.operator in _CONDITION_VALUELESS_OPERATORS:
            if self.value not in (None, ""):
                raise ValueError(f"{self.operator}: value must be omitted")
            return self

        if self.value is None:
            raise ValueError(f"{self.operator}: value is required")

        if self.operator in _CONDITION_MULTI_VALUE_OPERATORS:
            values = self.value if isinstance(self.value, list) else [self.value]
            if not values:
                raise ValueError(f"{self.operator}: at least one value is required")
            for value in values:
                if isinstance(value, str) and not value.strip():
                    raise ValueError(f"{self.operator}: values must not be empty")
            return self

        if isinstance(self.value, list):
            raise ValueError(f"{self.operator}: value must be scalar")
        if isinstance(self.value, str) and not self.value.strip():
            raise ValueError(f"{self.operator}: value must not be empty")
        return self

    def to_config(self) -> dict[str, object]:
        data = self.model_dump(mode="json", exclude_none=True)
        if self.operator in _CONDITION_VALUELESS_OPERATORS:
            data.pop("value", None)
        return data


def _conditions_to_config(conditions: list[FactCondition]) -> list[dict[str, object]]:
    return [condition.to_config() for condition in conditions]


# ── Kind-specific config payloads ────────────────────────────────────────────


class FactOperand(BaseModel):
    """One fact-table aggregation operand (a single metric or one side of a ratio).

    ``measure_column`` and ``distinct_column`` must be valid identifiers
    belonging to the referenced fact table. ``row_filters``, ``filter_sql``, and
    ``conditions`` are ANDed together at collection time.
    """

    model_config = ConfigDict(extra="forbid")

    fact_table_id: uuid.UUID
    aggregation: MetricAggregation
    measure_column: str | None = Field(default=None, min_length=1, max_length=255)
    distinct_column: str | None = Field(default=None, min_length=1, max_length=255)
    # Names of named filters defined on this operand's fact table; ALL are ANDed.
    row_filters: list[str] = Field(default_factory=list, max_length=100)
    # Free-text boolean WHERE fragment, ANDed with the named filters.
    filter_sql: str | None = Field(default=None, min_length=1, max_length=32768)
    # Visual column/operator/value rows, ANDed with named filters + filter_sql.
    conditions: list[FactCondition] = Field(default_factory=list, max_length=100)

    @field_validator("measure_column", "distinct_column")
    @classmethod
    def _check_identifier_fields(cls, value: str | None) -> str | None:
        return _validate_optional_identifier(value)

    @field_validator("row_filters")
    @classmethod
    def _check_row_filters(cls, value: list[str]) -> list[str]:
        return _validate_row_filter_names(value)

    @field_validator("filter_sql")
    @classmethod
    def _check_filter_sql(cls, value: str | None) -> str | None:
        return _validate_optional_filter_sql(value)

    @model_validator(mode="after")
    def validate_operand(self) -> FactOperand:
        _validate_fact_operand_columns(
            aggregation=self.aggregation,
            measure_column=self.measure_column,
            distinct_column=self.distinct_column,
            role="operand",
        )
        return self

    def to_config(self) -> dict[str, object]:
        """JSON-safe operand dict for the metric ``config`` column."""
        return {
            "fact_table_id": str(self.fact_table_id),
            "aggregation": self.aggregation.value,
            "measure_column": self.measure_column,
            "distinct_column": self.distinct_column,
            "row_filters": self.row_filters,
            "filter_sql": self.filter_sql,
            "conditions": _conditions_to_config(self.conditions),
        }


# The value column a ``sql`` metric projects when ``value_column`` is None. Must
# match ``core.metrics.coercion.SQL_VALUE_COLUMN``, the fallback the collector applies.
DEFAULT_SQL_VALUE_COLUMN = "value"


class SqlConfig(BaseModel):
    """Config JSON for a ``sql`` metric: a user-authored per-bucket SELECT/CTE."""

    model_config = ConfigDict(extra="forbid")

    metric_sql: str = Field(min_length=1)
    time_column: str = Field(min_length=1, max_length=255)
    # Projected column that carries the measure. ``None`` means a column named
    # ``value``.
    value_column: str | None = Field(default=None, min_length=1, max_length=255)

    @field_validator("metric_sql")
    @classmethod
    def _check_metric_sql(cls, value: str) -> str:
        return validate_select_sql_safety(value)

    @field_validator("time_column")
    @classmethod
    def _check_time_column(cls, value: str) -> str:
        return validate_identifier(value)

    @field_validator("value_column")
    @classmethod
    def _check_value_column(cls, value: str | None) -> str | None:
        return _validate_optional_identifier(value)

    @model_validator(mode="after")
    def _check_sql_projects_its_named_columns(self) -> SqlConfig:
        """Verify the outer SELECT projects both ``time_column`` and the value column.

        Matches ``_collect_sql`` so queries like ``SELECT * FROM cte`` fail at
        save time instead of failing collection. Checks ``time_column`` first,
        then ``value_column`` (defaulting to ``DEFAULT_SQL_VALUE_COLUMN``).
        """
        try:
            # Field validators already passed SQL safety, so any failure here is
            # a missing ``time_column`` projection; re-raise with its name.
            validate_select_sql(
                self.metric_sql, value_column=self.time_column, time_column=self.time_column
            )
        except ValueError:
            msg = f"Metric SQL must project the time column {self.time_column!r}"
            raise ValueError(msg) from None
        validate_select_sql(
            self.metric_sql,
            value_column=self.value_column or DEFAULT_SQL_VALUE_COLUMN,
            time_column=self.time_column,
        )
        return self


# ── Shared catalog fields ────────────────────────────────────────────────────


class _CreateHalves(Protocol):
    """A create variant: these presentation fields mixed with a kind definition."""

    def _shared_values(self) -> dict[str, object]: ...

    def to_definition_values(self) -> dict[str, object]: ...


class _MetricDefinitionBase(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    display_name: str = Field(min_length=1, max_length=255)
    description: str = ""
    color: str = Field(default="#6366f1", pattern=r"^#[0-9a-fA-F]{6}$")
    # Catalog position. ``None`` (or 0) appends after ``max(order)`` in the
    # service. Kept nullable so clients can omit it.
    order: Int32 | None = None
    unit: str | None = Field(default=None, max_length=50)
    status: MetricStatus = MetricStatus.draft
    owner_id: uuid.UUID | None = None
    reviewed: bool = False
    breakdown_columns: list[str] = Field(default_factory=list)
    breakdown_values_limit: int | None = Field(default=None, ge=1, le=INT32_MAX)
    app_version_column: str | None = Field(default=None, min_length=1, max_length=255)
    platform_column: str | None = Field(default=None, min_length=1, max_length=255)
    anomaly_detection_enabled: bool = True

    @field_validator("app_version_column", "platform_column")
    @classmethod
    def _check_optional_identifier_columns(cls, value: str | None) -> str | None:
        return _validate_optional_identifier(value)

    @field_validator("breakdown_columns")
    @classmethod
    def _check_breakdown_columns(cls, value: list[str]) -> list[str]:
        return _normalise_breakdown_columns(value)

    def _shared_values(self) -> dict[str, object]:
        return {
            "name": self.name,
            "display_name": self.display_name,
            "description": self.description,
            "color": self.color,
            "order": self.order,
            "unit": self.unit,
            "status": self.status,
            "owner_id": self.owner_id,
            "reviewed": self.reviewed,
            "breakdown_columns": self.breakdown_columns,
            "breakdown_values_limit": self.breakdown_values_limit,
            "app_version_column": self.app_version_column,
            "platform_column": self.platform_column,
            "anomaly_detection_enabled": self.anomaly_detection_enabled,
        }

    def to_create_values(self: _CreateHalves) -> dict[str, object]:
        return {**self._shared_values(), **self.to_definition_values()}


# ── Kind-specific definition variants (kind + collection config) ─────────────
# Reused by both create and ``MetricDefinitionConfigUpdate`` so kind validation
# lives in one place. ``to_definition_values()`` emits the recomputed columns.


class FactMetricDefinition(BaseModel):
    """Kind and collection config for a ``fact`` metric.

    ``single`` uses the top-level ``fact_table_id``, ``aggregation``, and filter
    fields. ``ratio`` uses ``numerator`` and ``denominator`` operands, which may
    reference different fact tables. Data sources come from the fact tables.
    """

    # An ignored filter key would save a metric that counts every row.
    model_config = ConfigDict(extra="forbid")

    kind: Literal[MetricKind.fact] = MetricKind.fact
    composition: MetricComposition = MetricComposition.single
    interval: ScanInterval
    replay_chunk_interval: ScanInterval | None = None

    # SINGLE operand (reuses the model's fact_table_id / aggregation columns).
    fact_table_id: uuid.UUID | None = None
    aggregation: MetricAggregation | None = None
    measure_column: str | None = Field(default=None, min_length=1, max_length=255)
    distinct_column: str | None = Field(default=None, min_length=1, max_length=255)
    # Names of named filters on the fact table (ALL ANDed) + a free-text WHERE.
    row_filters: list[str] = Field(default_factory=list, max_length=100)
    filter_sql: str | None = Field(default=None, min_length=1, max_length=32768)
    conditions: list[FactCondition] = Field(default_factory=list, max_length=100)

    # RATIO operands.
    numerator: FactOperand | None = None
    denominator: FactOperand | None = None

    @field_validator("measure_column", "distinct_column")
    @classmethod
    def _check_single_identifier_fields(cls, value: str | None) -> str | None:
        return _validate_optional_identifier(value)

    @field_validator("row_filters")
    @classmethod
    def _check_single_row_filters(cls, value: list[str]) -> list[str]:
        return _validate_row_filter_names(value)

    @field_validator("filter_sql")
    @classmethod
    def _check_single_filter_sql(cls, value: str | None) -> str | None:
        return _validate_optional_filter_sql(value)

    @model_validator(mode="after")
    def validate_kind(self) -> FactMetricDefinition:
        if self.composition not in _FACT_COMPOSITIONS:
            raise ValueError(
                f"fact metric composition must be 'single' or 'ratio', got "
                f"'{self.composition.value}'"
            )
        if self.composition is MetricComposition.single:
            self._validate_single()
        else:
            self._validate_ratio()
        check_replay_chunk_against_interval(
            interval=self.interval,
            replay_chunk_interval=self.replay_chunk_interval,
        )
        return self

    def _validate_single(self) -> None:
        if self.numerator is not None or self.denominator is not None:
            raise ValueError("single fact metric must not set numerator/denominator operands")
        if self.fact_table_id is None or self.aggregation is None:
            raise ValueError("single fact metric requires fact_table_id and aggregation")
        _validate_fact_operand_columns(
            aggregation=self.aggregation,
            measure_column=self.measure_column,
            distinct_column=self.distinct_column,
            role="single",
        )

    def _validate_ratio(self) -> None:
        if self.numerator is None or self.denominator is None:
            raise ValueError("ratio fact metric requires both numerator and denominator operands")
        if (
            self.fact_table_id is not None
            or self.aggregation is not None
            or self.measure_column is not None
            or self.distinct_column is not None
            or self.row_filters
            or self.filter_sql is not None
            or self.conditions
        ):
            raise ValueError(
                "ratio fact metric must not set top-level single-operand fields; "
                "use numerator/denominator"
            )

    def to_definition_values(self) -> dict[str, object]:
        if self.composition is MetricComposition.single:
            fact_table_id = self.fact_table_id
            aggregation = self.aggregation
            config: dict[str, object] = {
                "measure_column": self.measure_column,
                "distinct_column": self.distinct_column,
                "row_filters": self.row_filters,
                "filter_sql": self.filter_sql,
                "conditions": _conditions_to_config(self.conditions),
            }
        else:
            if self.numerator is None or self.denominator is None:
                raise ValueError("ratio fact metric requires both numerator and denominator")
            fact_table_id = self.numerator.fact_table_id
            aggregation = self.numerator.aggregation
            config = {
                "numerator": self.numerator.to_config(),
                "denominator": self.denominator.to_config(),
            }
        return {
            "kind": self.kind,
            "aggregation": aggregation,
            "composition": self.composition,
            "config": config,
            "fact_table_id": fact_table_id,
            "data_source_id": None,
            "interval": self.interval,
            "replay_chunk_interval": self.replay_chunk_interval,
            "numerator_event_id": None,
            "numerator_event_type_id": None,
            "denominator_event_id": None,
            "denominator_event_type_id": None,
        }


class SqlMetricDefinition(BaseModel):
    """Kind + collection config for a ``sql`` metric: SELECT + its data source."""

    kind: Literal[MetricKind.sql] = MetricKind.sql
    config: SqlConfig
    data_source_id: uuid.UUID
    interval: ScanInterval
    replay_chunk_interval: ScanInterval | None = None

    @model_validator(mode="after")
    def validate_kind(self) -> SqlMetricDefinition:
        check_replay_chunk_against_interval(
            interval=self.interval,
            replay_chunk_interval=self.replay_chunk_interval,
        )
        return self

    def to_definition_values(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "aggregation": None,
            "composition": None,
            "config": self.config.model_dump(),
            "fact_table_id": None,
            "data_source_id": self.data_source_id,
            "interval": self.interval,
            "replay_chunk_interval": self.replay_chunk_interval,
            "numerator_event_id": None,
            "numerator_event_type_id": None,
            "denominator_event_id": None,
            "denominator_event_type_id": None,
        }


class EventCompositionMetricDefinition(BaseModel):
    """Kind + config for an ``event_composition`` metric; no data source / interval.

    Numerator/denominator are each given as exactly one ref: an ``event_id`` or
    an ``event_type_id``. ``single``/``per_distinct_user`` use the numerator
    only; ``ratio`` requires both numerator and denominator.
    """

    kind: Literal[MetricKind.event_composition] = MetricKind.event_composition
    composition: MetricComposition
    numerator_event_id: uuid.UUID | None = None
    numerator_event_type_id: uuid.UUID | None = None
    denominator_event_id: uuid.UUID | None = None
    denominator_event_type_id: uuid.UUID | None = None
    # Denominator column for ``per_distinct_user``; ``None`` uses ``user_id``.
    user_id_column: str | None = Field(default=None, min_length=1, max_length=255)

    @field_validator("user_id_column")
    @classmethod
    def _check_user_id_column(cls, value: str | None) -> str | None:
        return _validate_optional_identifier(value)

    @model_validator(mode="after")
    def validate_kind(self) -> EventCompositionMetricDefinition:
        _validate_single_ref(
            self.numerator_event_id,
            self.numerator_event_type_id,
            role="numerator",
            required=True,
        )
        is_ratio = self.composition == MetricComposition.ratio
        _validate_single_ref(
            self.denominator_event_id,
            self.denominator_event_type_id,
            role="denominator",
            required=is_ratio,
        )
        if not is_ratio and (
            self.denominator_event_id is not None or self.denominator_event_type_id is not None
        ):
            # Reject unused denominator refs on non-ratio metrics so event-merge
            # guards do not compare a stale denominator against the numerator.
            msg = "denominator is only valid for ratio composition"
            raise ValueError(msg)
        if (
            self.user_id_column is not None
            and self.composition != MetricComposition.per_distinct_user
        ):
            msg = "user_id_column only applies to per_distinct_user composition"
            raise ValueError(msg)
        return self

    def to_definition_values(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "aggregation": None,
            "composition": self.composition,
            "config": (
                {"user_id_column": self.user_id_column} if self.user_id_column is not None else {}
            ),
            "fact_table_id": None,
            "data_source_id": None,
            "interval": None,
            "replay_chunk_interval": None,
            "numerator_event_id": self.numerator_event_id,
            "numerator_event_type_id": self.numerator_event_type_id,
            "denominator_event_id": self.denominator_event_id,
            "denominator_event_type_id": self.denominator_event_type_id,
        }


# ── Discriminated create variants (presentation + definition) ────────────────
# Each create variant = shared presentation fields + one kind definition. The
# full create row is the union of both halves.


class FactMetricCreate(_MetricDefinitionBase, FactMetricDefinition):
    pass


class SqlMetricCreate(_MetricDefinitionBase, SqlMetricDefinition):
    pass


class EventCompositionMetricCreate(_MetricDefinitionBase, EventCompositionMetricDefinition):
    pass


def _validate_single_ref(
    event_id: uuid.UUID | None,
    event_type_id: uuid.UUID | None,
    *,
    role: str,
    required: bool,
) -> None:
    provided = [ref for ref in (event_id, event_type_id) if ref is not None]
    if not provided:
        if required:
            raise ValueError(f"{role} requires an event_id or event_type_id")
        return
    if len(provided) > 1:
        raise ValueError(f"{role} accepts only one of event_id or event_type_id")


MetricDefinitionCreate = Annotated[
    FactMetricCreate | SqlMetricCreate | EventCompositionMetricCreate,
    Field(discriminator="kind"),
]


# The kind + collection definition accepted on UPDATE: the same discriminated
# union as create, minus the presentation fields (which keep their own top-level
# update fields) and minus the immutable internal ``name``. Re-validated with the
# exact create-time logic; the service overwrites the identity/config columns
# from ``to_definition_values()``.
MetricDefinitionConfigUpdate = Annotated[
    FactMetricDefinition | SqlMetricDefinition | EventCompositionMetricDefinition,
    Field(discriminator="kind"),
]


# ── Update / bulk ────────────────────────────────────────────────────────────


# The update fields whose MetricDefinition column is NOT NULL, so an explicit
# ``null`` from a client is a 422 and not a DB-level 500 — see
# ``schemas/not_null_update``. ``owner_id``, ``unit``, ``breakdown_values_limit``,
# ``app_version_column``, ``platform_column`` and ``definition`` are deliberately
# absent: each is nullable, and a null on them means "clear this".
_METRIC_NOT_NULL_UPDATE_FIELDS = frozenset(
    {
        "display_name",
        "description",
        "color",
        "order",
        "status",
        "reviewed",
        "breakdown_columns",
        "anomaly_detection_enabled",
    }
)


class MetricDefinitionUpdate(BaseModel):
    """Partial update of metric metadata and optional ``definition`` config.

    ``name`` is immutable. Changing the effective ``definition`` clears
    collected history and returns 409 while a collection is in flight;
    resending an unchanged definition keeps history.
    """

    # Internal pointers kept out of the OpenAPI docstring: semantic comparison
    # is ``_definition_values_changed``, and the in-flight 409 check is
    # ``_reject_definition_change_during_collection``.

    display_name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    order: Int32 | None = None
    unit: str | None = Field(default=None, max_length=50)
    status: MetricStatus | None = None
    owner_id: uuid.UUID | None = None
    reviewed: bool | None = None
    breakdown_columns: list[str] | None = None
    breakdown_values_limit: int | None = Field(default=None, ge=1, le=INT32_MAX)
    app_version_column: str | None = Field(default=None, max_length=255)
    platform_column: str | None = Field(default=None, max_length=255)
    anomaly_detection_enabled: bool | None = None
    definition: MetricDefinitionConfigUpdate | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_explicit_nulls(cls, data: object) -> object:
        return reject_explicit_nulls(data, _METRIC_NOT_NULL_UPDATE_FIELDS)

    @field_validator("app_version_column", "platform_column")
    @classmethod
    def _check_optional_identifier_columns(cls, value: str | None) -> str | None:
        return _validate_optional_identifier(value)

    @field_validator("breakdown_columns")
    @classmethod
    def _check_breakdown_columns(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _normalise_breakdown_columns(value)


# The bulk route's own NOT NULL subset. Spelled out rather than intersected with
# the single-metric set so the two lists can be read side by side; the bulk
# schema simply has fewer fields.
_BULK_NOT_NULL_UPDATE_FIELDS = frozenset({"status", "reviewed", "anomaly_detection_enabled"})


class MetricDefinitionBulkUpdate(BaseModel):
    metric_ids: list[uuid.UUID] = Field(min_length=1)
    status: MetricStatus | None = None
    owner_id: uuid.UUID | None = None
    reviewed: bool | None = None
    anomaly_detection_enabled: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_explicit_nulls(cls, data: object) -> object:
        # The bulk route feeds ``exclude_unset`` values straight into
        # ``update(...).values()``, so a null lands on the column the same way
        # the single-metric PATCH's ``setattr`` does. ``owner_id`` stays out of
        # the set: a null there unassigns the owner across the selection.
        return reject_explicit_nulls(data, _BULK_NOT_NULL_UPDATE_FIELDS)

    @model_validator(mode="after")
    def validate_has_update(self) -> MetricDefinitionBulkUpdate:
        # Use the set of explicitly-provided fields so an explicit ``owner_id:
        # null`` counts as an update (it unassigns the owner) rather than being
        # treated as "no value given".
        if not (self.model_fields_set - {"metric_ids"}):
            raise ValueError(
                "At least one of status, owner_id, reviewed or "
                "anomaly_detection_enabled must be provided"
            )
        return self


# Reorders a subset or full catalog by reassigning the existing order slots of
# the given metrics. Ids must be unique (duplicates return 400). Kept as a
# comment rather than a docstring so OpenAPI schema descriptions stay unchanged.
class MetricDefinitionReorder(BaseModel):
    metric_ids: list[uuid.UUID] = Field(min_length=1)


class MetricDefinitionMove(BaseModel):
    direction: Literal["up", "down"]
    visible_metric_ids: list[uuid.UUID] | None = None


# ── Read models ──────────────────────────────────────────────────────────────


class MetricDefinitionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    name: str
    display_name: str
    description: str
    color: str
    order: int
    unit: str | None
    status: MetricStatus
    owner_id: uuid.UUID | None
    reviewed: bool
    kind: MetricKind
    aggregation: MetricAggregation | None
    composition: MetricComposition | None
    config: dict[str, object]
    fact_table_id: uuid.UUID | None
    breakdown_columns: list[str]
    breakdown_values_limit: int | None
    app_version_column: str | None
    platform_column: str | None
    data_source_id: uuid.UUID | None
    interval: ScanInterval | None
    replay_chunk_interval: ScanInterval | None
    numerator_event_id: uuid.UUID | None
    numerator_event_type_id: uuid.UUID | None
    denominator_event_id: uuid.UUID | None
    denominator_event_type_id: uuid.UUID | None
    anomaly_detection_enabled: bool
    last_collected_at: datetime | None
    last_collection_status: str | None
    last_collection_error: str | None
    created_at: datetime
    updated_at: datetime


class MetricDefinitionDetailResponse(MetricDefinitionResponse):
    """Metric detail plus exact read-time scheduler state."""

    # ``None`` means draft/archived/event-composition/no interval.
    next_collection_at: datetime | None = None
    collection_due: bool = False


class MetricDefinitionListItem(BaseModel):
    """Slim list row: the catalog table fields, without the heavier config/refs."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    name: str
    display_name: str
    description: str
    color: str
    order: int
    unit: str | None
    status: MetricStatus
    owner_id: uuid.UUID | None
    reviewed: bool
    kind: MetricKind
    aggregation: MetricAggregation | None
    composition: MetricComposition | None
    interval: ScanInterval | None
    anomaly_detection_enabled: bool
    last_collected_at: datetime | None
    last_collection_status: str | None
    created_at: datetime
    updated_at: datetime

    # --- Read-time enrichment (populated by the list service, not the ORM) ---
    # Latest collected value + its bucket, the latest open anomaly signal, and a
    # short sparkline of recent values — for the catalog row's value/status/spark
    # cells. All default to "no data" so the model validates straight off the ORM
    # before enrichment is merged in.
    latest_value: float | None = None
    latest_bucket: datetime | None = None
    latest_signal: MetricSignalResponse | None = None
    spark: list[float] = []


class MetricDefinitionListResponse(BaseModel):
    items: list[MetricDefinitionListItem]
    total: int
    # Server-side, so the catalog KPI strip does not pair a project-wide total
    # with a count taken off the loaded page.
    active_total: int = 0


class MetricPreviewRequest(BaseModel):
    """Stateless dry-run request for a ``sql`` metric query (nothing is saved).

    Only structural fields are validated with 422; SQL syntax, read-only rules,
    and missing columns return HTTP 200 with ``error`` populated.
    """

    data_source_id: uuid.UUID
    sql: str = Field(min_length=1)
    time_column: str = Field(min_length=1, max_length=255)
    # None keeps the documented ``value`` convention (same default as SqlConfig).
    value_column: str | None = Field(default=None, min_length=1, max_length=255)
    interval: ScanInterval


class FactOperandPreviewResponse(BaseModel):
    """Dry-run outcome for one ``FactOperand`` row filter (1-row warehouse probe).

    Filter and column errors return HTTP 200 with ``error`` set instead of 5xx.
    """

    columns: list[str] = Field(default_factory=list)
    row_count: int = 0
    error: str | None = None


class MetricPreviewPoint(BaseModel):
    """One interval-floored (bucket, value) preview point."""

    bucket: datetime
    value: float


class MetricPreviewResponse(BaseModel):
    """Preview outcome; user-level failures set ``error`` with empty ``points``."""

    columns: list[str] = Field(default_factory=list)
    points: list[MetricPreviewPoint] = Field(default_factory=list)
    point_count: int = 0
    truncated: bool = False
    error: str | None = None


# The body of ``POST /metrics/series-preview``: the kind + collection
# definition a save would send for a ``fact`` or ``event_composition`` metric,
# validated by the very classes the create and update paths use, so a draft that
# previews is a draft that saves. ``sql`` metrics keep their own ``/preview``.
MetricSeriesPreviewRequest = Annotated[
    FactMetricDefinition | EventCompositionMetricDefinition,
    Field(discriminator="kind"),
]


class MetricCollectNowResponse(BaseModel):
    """202 response when queueing a manual metric collection.

    ``window_from`` and ``window_to`` report the ``[from, to)`` backfill window
    for ``fact`` and ``sql`` metrics, or ``None`` for ``event_composition``. For a
    ``fact`` metric the window covers every metric in the shared batch.
    ``metric_count`` is how many metrics that batch refreshes.
    """

    metric_id: uuid.UUID
    status: Literal["queued"] = "queued"
    window_from: datetime | None = None
    window_to: datetime | None = None
    task_id: str | None = None
    metric_count: int = 1


class MetricGeneratedSqlQuery(BaseModel):
    """One primary SQL statement from a shared fact-collection batch.

    Grouped by interval and fact table, and optionally split into replay
    chunks. ``metric_ids`` lists the metrics folded into this query.
    """

    role: Literal["primary"] = "primary"
    label: str
    fact_table_id: uuid.UUID
    fact_table_name: str
    interval: str
    window_from: datetime
    window_to: datetime
    metric_ids: list[uuid.UUID]
    sql: str


class MetricGeneratedSqlResponse(BaseModel):
    queries: list[MetricGeneratedSqlQuery]
    breakdown_queries_omitted: bool = True
