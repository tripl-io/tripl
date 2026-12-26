"""Turning stored metric config into validated SQL condition fragments.

Shared by the fact-metrics batch runner, the ``event_composition`` collector,
and the metric preview.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TypeGuard

from tripl.core.adapters.measure_validator import (
    TRINO_DIALECTS,
    SqlDialect,
    coerce_aggregation,
    parse_utc_timestamp,
    quote_identifier,
    quote_sql_literal,
    quote_sql_string_literal,
    quote_timestamp_literal,
    requires_measure,
    time_kind_of,
    validate_identifier,
    validate_measure_column,
    validate_sql_fragment,
)
from tripl.core.errors import CollectionError
from tripl.core.warehouse_types import TimeKind
from tripl.models.domain_enums import MetricAggregation
from tripl.models.fact_table import FactTable


def config_str(config: Mapping[str, object], key: str) -> str | None:
    """Return ``config[key]`` only when it is a non-empty string, else ``None``."""
    value = config.get(key)
    return value if isinstance(value, str) and value else None


def _config_str_list(config: Mapping[str, object], key: str) -> list[str]:
    """Return ``config[key]`` as a list of non-empty strings (else ``[]``)."""
    value = config.get(key)
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item]


@dataclass(frozen=True)
class FactCondition:
    """One stored visual condition row after defensive config parsing."""

    column: str
    operator: str
    value: object | None


_CONDITION_VALUELESS_OPERATORS = frozenset({"is_null", "is_not_null", "is_true", "is_false"})
_CONDITION_MULTI_VALUE_OPERATORS = frozenset({"in", "not_in"})
_CONDITION_BINARY_OPERATORS = {
    "eq": "=",
    "ne": "!=",
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
}
_CONDITION_OPERATORS = frozenset(
    {
        *_CONDITION_VALUELESS_OPERATORS,
        *_CONDITION_MULTI_VALUE_OPERATORS,
        *_CONDITION_BINARY_OPERATORS.keys(),
        "contains",
        "not_contains",
        "like",
        "not_like",
    }
)


type _SqlLiteralValue = str | int | float | bool


def _is_sql_literal_value(value: object) -> TypeGuard[_SqlLiteralValue]:
    return isinstance(value, (str, int, float, bool))


@dataclass(frozen=True)
class FactOperand:
    """One resolved fact operand (the single metric, or one ratio side)."""

    fact_table_id: uuid.UUID
    aggregation: MetricAggregation
    measure_column: str | None
    distinct_column: str | None
    row_filters: tuple[str, ...]
    filter_sql: str | None
    conditions: tuple[FactCondition, ...]


def operand_from_config(raw: Mapping[str, object]) -> FactOperand:
    """Parse one fact operand from its ``config`` mapping."""
    fact_table_id = raw.get("fact_table_id")
    aggregation = raw.get("aggregation")
    if not isinstance(fact_table_id, str) or not isinstance(aggregation, str):
        msg = "fact ratio operand requires fact_table_id and aggregation in config"
        raise CollectionError(msg)
    return FactOperand(
        fact_table_id=uuid.UUID(fact_table_id),
        aggregation=coerce_aggregation(aggregation),
        measure_column=config_str(raw, "measure_column"),
        distinct_column=config_str(raw, "distinct_column"),
        row_filters=tuple(_config_str_list(raw, "row_filters")),
        filter_sql=config_str(raw, "filter_sql"),
        conditions=_conditions_from_config(raw),
    )


def _conditions_from_config(raw: Mapping[str, object]) -> tuple[FactCondition, ...]:
    raw_conditions = raw.get("conditions", [])
    if raw_conditions is None:
        return ()
    if not isinstance(raw_conditions, list):
        msg = "fact operand conditions must be a list"
        raise CollectionError(msg)

    conditions: list[FactCondition] = []
    for raw_condition in raw_conditions:
        if not isinstance(raw_condition, Mapping):
            msg = "fact operand condition entries must be objects"
            raise CollectionError(msg)
        column = raw_condition.get("column")
        operator = raw_condition.get("operator")
        if not isinstance(column, str) or not isinstance(operator, str):
            msg = "fact operand condition requires column and operator"
            raise CollectionError(msg)
        try:
            column = validate_identifier(column)
        except ValueError as exc:
            msg = f"fact operand condition has invalid column {column!r}"
            raise CollectionError(msg) from exc
        if operator not in _CONDITION_OPERATORS:
            msg = f"fact operand condition has unsupported operator {operator!r}"
            raise CollectionError(msg)
        conditions.append(
            FactCondition(column=column, operator=operator, value=raw_condition.get("value"))
        )
    return tuple(conditions)


def fact_operand_measure(operand: FactOperand) -> str | None:
    """Effective measure column the adapter aggregates for this operand."""
    if operand.aggregation is MetricAggregation.count:
        return None
    if operand.aggregation is MetricAggregation.count_distinct:
        return operand.distinct_column
    return operand.measure_column


def _checked_fragment(fragment: str, label: str) -> str:
    """``fragment`` after the read-only gate, raising ``CollectionError`` on refusal.

    The gate only gets stricter, so a fragment saved under an older one can fail
    here; a bare ``ValueError`` would hide the reason from the user who can fix it.
    """
    try:
        return validate_sql_fragment(fragment)
    except ValueError as exc:
        msg = f"{label}: {exc}"
        raise CollectionError(msg) from exc


def _resolve_named_filter_fragment(fact_table: FactTable, name: str) -> str:
    """Resolve one named row filter to its validated boolean WHERE fragment."""
    for row_filter in fact_table.row_filters or []:
        if isinstance(row_filter, Mapping) and row_filter.get("name") == name:
            fragment = row_filter.get("sql")
            if isinstance(fragment, str) and fragment:
                return _checked_fragment(fragment, f"row filter {name!r}")
    msg = f"row filter {name!r} is not defined on fact table {fact_table.id}"
    raise CollectionError(msg)


def _condition_literal(value: object, dialect: SqlDialect) -> str:
    if not _is_sql_literal_value(value):
        msg = "fact operand condition value must be a scalar"
        raise CollectionError(msg)
    try:
        return quote_sql_literal(value, dialect)
    except ValueError as exc:
        msg = f"fact operand condition value is invalid: {exc}"
        raise CollectionError(msg) from exc


def _condition_scalar_literal(
    value: object,
    *,
    dialect: SqlDialect,
    time_kind: TimeKind,
    column_type: str | None,
) -> str:
    """One comparison literal, typed as a UTC timestamp when the column is a time column.

    An offset-less literal is read in the column's timezone (ClickHouse) or the
    session's (PostgreSQL); the typed literal pins UTC.
    """
    if time_kind is not TimeKind.unsupported and isinstance(value, str):
        moment = parse_utc_timestamp(value)
        if moment is not None:
            return quote_timestamp_literal(moment, dialect, kind=time_kind)

    normalized_type = column_type.strip().lower() if column_type is not None else None
    if normalized_type == "number":
        if isinstance(value, bool):
            msg = "numeric column requires a numeric value, not a boolean"
            raise CollectionError(msg)
        literal = _condition_literal(value, dialect)
        if isinstance(value, str) and literal.startswith("'"):
            msg = "numeric column requires a numeric value"
            raise CollectionError(msg)
        return literal
    if normalized_type == "bool":
        if isinstance(value, bool):
            return _condition_literal(value, dialect)
        if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
            return _condition_literal(value, dialect)
        msg = "boolean column requires true or false"
        raise CollectionError(msg)
    if normalized_type == "string":
        if not _is_sql_literal_value(value):
            msg = "fact operand condition value must be a scalar"
            raise CollectionError(msg)
        text = str(value).lower() if isinstance(value, bool) else str(value)
        try:
            return quote_sql_string_literal(text, dialect)
        except ValueError as exc:
            msg = f"fact operand condition value is invalid: {exc}"
            raise CollectionError(msg) from exc
    return _condition_literal(value, dialect)


def _condition_text(value: object, dialect: SqlDialect) -> str:
    if not _is_sql_literal_value(value):
        msg = "fact operand condition value must be a scalar"
        raise CollectionError(msg)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return _condition_literal(value, dialect)
    text = value.strip()
    if not text:
        msg = "fact operand condition value must not be empty"
        raise CollectionError(msg)
    return text


def _escape_like_wildcards(text: str) -> str:
    """Neutralise ``%`` and ``_`` so ``contains`` matches literally.

    Escape the backslash FIRST. A dialect without a default LIKE escape must also
    emit an ``ESCAPE`` clause. ``like`` / ``not_like`` must not come through here:
    there the pattern is the point.
    """
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _condition_list_literals(
    value: object,
    *,
    dialect: SqlDialect,
    time_kind: TimeKind,
    column_type: str | None,
) -> list[str]:
    values: list[object]
    if isinstance(value, list):
        values = list(value)
    elif isinstance(value, str):
        values = [part.strip() for part in value.split(",")]
    else:
        values = [value]

    literals = [
        _condition_scalar_literal(
            item,
            dialect=dialect,
            time_kind=time_kind,
            column_type=column_type,
        )
        for item in values
        if not (isinstance(item, str) and not item)
    ]
    if not literals:
        msg = "fact operand IN condition requires at least one value"
        raise CollectionError(msg)
    return literals


def resolve_condition_fragment(
    condition: FactCondition,
    *,
    dialect: SqlDialect,
    column_types: Mapping[str, str] | None = None,
    native_column_types: Mapping[str, str] | None = None,
) -> str:
    """Compile one visual condition into a boolean WHERE fragment for ``dialect``.

    ``column_types`` holds normalized types (number/bool/string/timestamp) for
    value validation; ``native_column_types`` holds the warehouse spelling
    (DATE/DATETIME/TIMESTAMP) so time-literal emission distinguishes them. The maps
    are not interchangeable: native types in ``column_types`` silently disable value
    validation.

    Security: there are no bound parameters, so the column must pass
    ``quote_identifier`` and every value must go through a ``quote_*`` helper.
    """
    quoted = quote_identifier(condition.column, dialect)
    operator = condition.operator
    value = condition.value
    time_kind = time_kind_of(condition.column, native_column_types or column_types)
    column_type = column_types.get(condition.column) if column_types is not None else None

    if operator == "is_null":
        return f"{quoted} IS NULL"
    if operator == "is_not_null":
        return f"{quoted} IS NOT NULL"
    if operator == "is_true":
        return f"{quoted} = TRUE"
    if operator == "is_false":
        return f"{quoted} = FALSE"

    if operator in _CONDITION_BINARY_OPERATORS:
        if value is None:
            msg = f"fact operand condition {operator!r} requires a value"
            raise CollectionError(msg)
        try:
            literal = _condition_scalar_literal(
                value,
                dialect=dialect,
                time_kind=time_kind,
                column_type=column_type,
            )
        except CollectionError as exc:
            if column_type is not None and str(exc).startswith("numeric column"):
                msg = f"numeric column {condition.column!r} requires a numeric value"
                raise CollectionError(msg) from exc
            raise
        return f"{quoted} {_CONDITION_BINARY_OPERATORS[operator]} {literal}"

    if operator in _CONDITION_MULTI_VALUE_OPERATORS:
        if value is None:
            msg = f"fact operand condition {operator!r} requires a value"
            raise CollectionError(msg)
        keyword = "NOT IN" if operator == "not_in" else "IN"
        try:
            literals = _condition_list_literals(
                value,
                dialect=dialect,
                time_kind=time_kind,
                column_type=column_type,
            )
        except CollectionError as exc:
            if column_type is not None and str(exc).startswith("numeric column"):
                msg = f"numeric column {condition.column!r} requires numeric values"
                raise CollectionError(msg) from exc
            raise
        return f"{quoted} {keyword} ({', '.join(literals)})"

    if operator in {"like", "not_like", "contains", "not_contains"}:
        if value is None:
            msg = f"fact operand condition {operator!r} requires a value"
            raise CollectionError(msg)
        text = _condition_text(value, dialect)
        pattern = (
            f"%{_escape_like_wildcards(text)}%"
            if operator in {"contains", "not_contains"}
            else text
        )
        keyword = "NOT LIKE" if operator in {"not_like", "not_contains"} else "LIKE"
        try:
            literal = quote_sql_string_literal(pattern, dialect)
        except ValueError as exc:
            msg = f"fact operand condition value is invalid: {exc}"
            raise CollectionError(msg) from exc
        # Snowflake and Trino have no default LIKE escape character.
        escape = ""
        if dialect is SqlDialect.snowflake:
            escape = " ESCAPE '\\\\'"
        elif dialect in TRINO_DIALECTS:
            escape = " ESCAPE '\\'"
        return f"{quoted} {keyword} {literal}{escape}"

    msg = f"fact operand condition has unsupported operator {operator!r}"
    raise CollectionError(msg)


def _fact_column_types(fact_table: FactTable) -> dict[str, str]:
    """``{column: bucketed type}`` from the fact table's introspected columns."""
    types: dict[str, str] = {}
    for column in fact_table.columns or []:
        if not isinstance(column, Mapping):
            continue
        name = column.get("name")
        type_name = column.get("type")
        if isinstance(name, str) and isinstance(type_name, str):
            types[name] = type_name
    return types


def _fact_native_column_types(fact_table: FactTable) -> dict[str, str]:
    """``{column: native warehouse type}`` with fallback to the bucketed type.

    The fallback keeps time literals typed for a fact table saved without
    ``native_type``.
    """
    types: dict[str, str] = {}
    for column in fact_table.columns or []:
        if not isinstance(column, Mapping):
            continue
        name = column.get("name")
        native = column.get("native_type")
        bucketed = column.get("type")
        type_name = native if isinstance(native, str) and native else bucketed
        if isinstance(name, str) and isinstance(type_name, str):
            types[name] = type_name
    return types


def resolve_combined_filter(
    fact_table: FactTable,
    *,
    dialect: SqlDialect,
    row_filters: tuple[str, ...],
    filter_sql: str | None,
    conditions: tuple[FactCondition, ...] = (),
) -> str | None:
    """Resolve named filters, free-text SQL, and visual conditions into one WHERE.

    Named filters and ``filter_sql`` are written for one warehouse and pass through
    verbatim after the read-only gate; only the conditions are rendered for ``dialect``.
    """
    fragments = [_resolve_named_filter_fragment(fact_table, name) for name in row_filters]
    if filter_sql is not None:
        fragments.append(_checked_fragment(filter_sql, "filter_sql"))
    column_types = _fact_column_types(fact_table)
    native_column_types = _fact_native_column_types(fact_table)
    fragments.extend(
        resolve_condition_fragment(
            condition,
            dialect=dialect,
            column_types=column_types,
            native_column_types=native_column_types,
        )
        for condition in conditions
    )
    if not fragments:
        return None
    return " AND ".join(f"({fragment})" for fragment in fragments)


def resolve_fact_operand_query(
    fact_table: FactTable, operand: FactOperand, *, dialect: SqlDialect
) -> str:
    """Resolve a fact operand's base query, applying its combined row filter."""
    source = fact_table.sql
    combined = resolve_combined_filter(
        fact_table,
        dialect=dialect,
        row_filters=operand.row_filters,
        filter_sql=operand.filter_sql,
        conditions=operand.conditions,
    )
    return filtered_fact_query(source, combined)


def filtered_fact_query(source: str, row_filter: str | None) -> str:
    """``source`` narrowed to the rows ``row_filter`` keeps; unchanged without one."""
    if row_filter is None:
        return source
    return f"SELECT * FROM ({source}) AS _filtered WHERE {row_filter}"


def breakdown_population_filter(
    operand_filters: Sequence[str | None], *, values_limit: int | None
) -> str | None:
    """The rows a breakdown's top-N values are ranked over, as one filter.

    These are the rows ANY operand reads. ``None`` is the whole fact table: an
    operand without a filter reads all of it, and an unlimited breakdown ranks nothing.
    """
    if values_limit is None:
        return None
    distinct: list[str] = []
    for row_filter in operand_filters:
        if row_filter is None:
            return None
        if row_filter not in distinct:
            distinct.append(row_filter)
    if len(distinct) == 1:
        return distinct[0]
    return " OR ".join(f"({row_filter})" for row_filter in distinct)


def validated_measure_column(measure: str, *, allowed_columns: set[str]) -> str:
    """Hold a measure column to the fact table's allowlist, raising ``CollectionError``.

    An empty allowlist DISABLES the column check: adapters fill ``_allowed_columns``
    only in ``get_columns``, and ``validate_measure_column`` / ``_validate_column``
    skip membership on an empty set. So introspect first, and refuse an empty result.
    A bare ``ValueError`` would reach the user as an internal error.
    """
    if not allowed_columns:
        msg = "fact table query returned no columns; cannot validate measure column"
        raise CollectionError(msg)
    try:
        return validate_measure_column(measure, allowed_columns)
    except ValueError as exc:
        raise CollectionError(str(exc)) from exc


def validate_breakdown_columns(
    breakdown_columns: Sequence[str], *, allowed_columns: set[str]
) -> None:
    """Hold breakdown dimensions to the fact table's column allowlist.

    The save-time check reads a stored snapshot, and the warehouse can drop a column
    after it; this one reads the live introspection.
    """
    if not breakdown_columns:
        return
    if not allowed_columns:
        msg = "fact table query returned no columns; cannot validate breakdown columns"
        raise CollectionError(msg)
    unknown = sorted({column for column in breakdown_columns if column not in allowed_columns})
    if unknown:
        listed = ", ".join(repr(column) for column in unknown)
        msg = f"breakdown column(s) {listed} are not columns of the fact table"
        raise CollectionError(msg)


def validate_condition_columns(operand: FactOperand, *, allowed_columns: set[str]) -> None:
    """Hold condition columns to the fact table's column allowlist.

    A live check for the same reason as :func:`validate_breakdown_columns`.
    """
    if not operand.conditions:
        return
    if not allowed_columns:
        msg = "fact table query returned no columns; cannot validate condition columns"
        raise CollectionError(msg)
    unknown = sorted(
        {
            condition.column
            for condition in operand.conditions
            if condition.column not in allowed_columns
        }
    )
    if unknown:
        listed = ", ".join(repr(column) for column in unknown)
        msg = f"condition column(s) {listed} are not columns of the fact table"
        raise CollectionError(msg)


def resolve_batch_operand(
    operand: FactOperand,
    *,
    fact_table: FactTable,
    allowed_columns: set[str],
    dialect: SqlDialect,
) -> tuple[str | None, str | None]:
    """Validate one operand's measure/condition columns and resolve its row filter."""
    measure = fact_operand_measure(operand)
    if requires_measure(operand.aggregation):
        if measure is None:
            msg = (
                f"aggregation {operand.aggregation.value!r} requires a "
                "measure_column / distinct_column"
            )
            raise CollectionError(msg)
        measure = validated_measure_column(measure, allowed_columns=allowed_columns)
    validate_condition_columns(operand, allowed_columns=allowed_columns)
    filter_sql = resolve_combined_filter(
        fact_table,
        dialect=dialect,
        row_filters=operand.row_filters,
        filter_sql=operand.filter_sql,
        conditions=operand.conditions,
    )
    return measure, filter_sql
