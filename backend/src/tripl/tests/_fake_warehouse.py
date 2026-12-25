"""A warehouse a test describes with data instead of re-implementing methods.

Not a test module. ``FakeWarehouse`` subclasses the real ``BaseAdapter``, so a
new abstract method or a changed signature is one edit here
(``test_fake_warehouse.py`` compares the signatures).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, override

from tripl.core.adapters.base import (
    AggregateSpec,
    BaseAdapter,
    ColumnInfo,
    FieldContractExpectation,
    FieldContractViolation,
    SchemaTable,
)
from tripl.models.domain_enums import MetricAggregation

type Row = tuple[object, ...]


class FakeWarehouse(BaseAdapter):
    """Answers every read from the rows it was built with, and records the call.

    Bucketed rows carry their bucket first and are cut to the requested window,
    as a warehouse's WHERE does; ``limit`` is recorded but not applied, so a test
    can hand the caller an over-long answer. A read whose rows were not given
    fails the test. For anything stateful or failing, override the one method.
    """

    def __init__(
        self,
        *,
        columns: Mapping[str, str] | None = None,
        count_rows: Sequence[Row] | None = None,
        breakdown_count_rows: Sequence[Row] | None = None,
        aggregate_rows: Sequence[Row] | None = None,
        aggregate_breakdown_rows: Sequence[Row] | None = None,
        multi_aggregate_rows: Sequence[Row] | None = None,
        multi_aggregate_breakdown_rows: Sequence[Row] | None = None,
        full_breakdown_rows: Sequence[Row] | None = None,
        preview: tuple[Sequence[str], Sequence[Row]] | None = None,
        json_samples: dict[str, dict[str, list[object]]] | None = None,
        contract_violations: Sequence[FieldContractViolation] | None = None,
        connection_error: Exception | None = None,
    ) -> None:
        self.columns = columns
        self.count_rows = count_rows
        self.breakdown_count_rows = breakdown_count_rows
        self.aggregate_rows = aggregate_rows
        self.aggregate_breakdown_rows = aggregate_breakdown_rows
        self.multi_aggregate_rows = multi_aggregate_rows
        self.multi_aggregate_breakdown_rows = multi_aggregate_breakdown_rows
        self.full_breakdown_rows = full_breakdown_rows
        self.preview = preview
        self.json_samples = json_samples
        self.contract_violations = contract_violations
        self.connection_error = connection_error
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def calls_to(self, method: str) -> list[dict[str, Any]]:
        """The arguments of every call to ``method``, by parameter name."""
        assert hasattr(BaseAdapter, method), f"no adapter method is named {method!r}"
        return [arguments for name, arguments in self.calls if name == method]

    def _record(self, method: str, arguments: dict[str, Any]) -> None:
        self.calls.append(
            (method, {k: v for k, v in arguments.items() if k not in ("self", "__class__")})
        )

    def _given[T](self, name: str) -> T:
        value = getattr(self, name)
        assert value is not None, f"the test gave this FakeWarehouse no {name!r}"
        return value

    def _window(self, name: str, time_from: datetime, time_to: datetime) -> list[Row]:
        rows: Sequence[Row] = self._given(name)
        low, high = _utc(time_from), _utc(time_to)
        return [row for row in rows if low <= _utc(row[0]) < high]

    @override
    def test_connection(self) -> bool:
        self._record("test_connection", {})
        if self.connection_error is not None:
            raise self.connection_error
        return True

    @override
    def get_columns(self, base_query: str) -> list[ColumnInfo]:
        self._record("get_columns", locals())
        columns: Mapping[str, str] = self._given("columns")
        return [ColumnInfo(name=name, type_name=type_name) for name, type_name in columns.items()]

    @override
    def get_schema_tables(self) -> list[SchemaTable]:
        raise NotImplementedError

    @override
    def get_preview_rows(
        self,
        base_query: str,
        limit: int = 10,
        *,
        time_column: str | None = None,
        time_from: datetime | None = None,
        time_to: datetime | None = None,
    ) -> tuple[list[str], list[Row]]:
        self._record("get_preview_rows", locals())
        names, rows = self._given("preview")
        return list(names), list(rows)

    @override
    def get_json_path_samples(
        self,
        base_query: str,
        json_columns: list[str],
        *,
        time_column: str | None = None,
        time_from: datetime | None = None,
        time_to: datetime | None = None,
        path_limit: int = 1000,
        sample_limit: int = 3,
        sample_row_limit: int = 1000,
        include_objects: bool = False,
    ) -> dict[str, dict[str, list[object]]]:
        self._record("get_json_path_samples", locals())
        samples: dict[str, dict[str, list[object]]] = self._given("json_samples")
        return {column: samples.get(column, {}) for column in json_columns}

    @override
    def validate_field_contracts(
        self,
        base_query: str,
        expectations: list[FieldContractExpectation],
        *,
        time_column: str | None = None,
        time_from: datetime | None = None,
        time_to: datetime | None = None,
        group_column: str | None = None,
        group_value: str | None = None,
        limit: int = 50000,
    ) -> list[FieldContractViolation]:
        self._record("validate_field_contracts", locals())
        return list(self._given("contract_violations"))

    @override
    def get_full_breakdown(
        self,
        base_query: str,
        regular_columns: list[str],
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None = None,
        time_column: str | None = None,
        time_from: datetime | None = None,
        time_to: datetime | None = None,
        limit: int = 50000,
    ) -> tuple[list[str], list[str], list[str], list[Row]]:
        self._record("get_full_breakdown", locals())
        return (
            list(regular_columns),
            list(json_columns),
            _json_value_names(json_columns, json_value_paths),
            list(self._given("full_breakdown_rows")),
        )

    @override
    def get_time_bucketed_counts(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        regular_columns: list[str],
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None,
        time_from: datetime,
        time_to: datetime,
        limit: int = 100000,
    ) -> tuple[list[str], list[str], list[Row]]:
        self._record("get_time_bucketed_counts", locals())
        return (
            [*regular_columns, *json_columns],
            _json_value_names(json_columns, json_value_paths),
            self._window("count_rows", time_from, time_to),
        )

    @override
    def get_time_bucketed_breakdown_counts_multi(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        breakdown_columns: list[str],
        regular_columns: list[str],
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None,
        time_from: datetime,
        time_to: datetime,
        values_limit: int | None = None,
        limit: int = 100000,
    ) -> tuple[list[str], list[str], list[Row]]:
        self._record("get_time_bucketed_breakdown_counts_multi", locals())
        return (
            [*regular_columns, *json_columns],
            _json_value_names(json_columns, json_value_paths),
            self._window("breakdown_count_rows", time_from, time_to),
        )

    @override
    def get_time_bucketed_aggregate(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        agg_fn: MetricAggregation,
        measure_column: str | None,
        regular_columns: list[str],
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None,
        time_from: datetime,
        time_to: datetime,
        limit: int = 100000,
    ) -> tuple[list[str], list[str], list[Row]]:
        self._record("get_time_bucketed_aggregate", locals())
        return (
            [*regular_columns, *json_columns],
            _json_value_names(json_columns, json_value_paths),
            self._window("aggregate_rows", time_from, time_to),
        )

    @override
    def get_time_bucketed_aggregate_breakdown(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        agg_fn: MetricAggregation,
        measure_column: str | None,
        breakdown_column: str,
        regular_columns: list[str],
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None,
        time_from: datetime,
        time_to: datetime,
        values_limit: int | None = None,
        limit: int = 100000,
    ) -> tuple[list[str], list[str], list[Row]]:
        self._record("get_time_bucketed_aggregate_breakdown", locals())
        return (
            [*regular_columns, *json_columns],
            _json_value_names(json_columns, json_value_paths),
            self._window("aggregate_breakdown_rows", time_from, time_to),
        )

    @override
    def get_time_bucketed_multi_aggregate(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        specs: list[AggregateSpec],
        time_from: datetime,
        time_to: datetime,
        *,
        limit: int = 100000,
    ) -> tuple[list[str], list[Row]]:
        self._record("get_time_bucketed_multi_aggregate", locals())
        rows = self._window("multi_aggregate_rows", time_from, time_to)
        return ["bucket", *(spec.key for spec in specs)], rows

    @override
    def get_time_bucketed_multi_aggregate_breakdown(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        breakdown_column: str,
        specs: list[AggregateSpec],
        time_from: datetime,
        time_to: datetime,
        *,
        values_limit: int | None = None,
        limit: int = 100000,
    ) -> tuple[list[str], list[Row]]:
        self._record("get_time_bucketed_multi_aggregate_breakdown", locals())
        rows = self._window("multi_aggregate_breakdown_rows", time_from, time_to)
        return ["bucket", "breakdown_value", "is_other", *(spec.key for spec in specs)], rows

    @override
    def close(self) -> None:
        self._record("close", {})


def _utc(moment: Any) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _json_value_names(
    json_columns: list[str], json_value_paths: dict[str, list[str]] | None
) -> list[str]:
    paths = json_value_paths or {}
    return [f"{column}.{path}" for column in json_columns for path in paths.get(column, [])]
