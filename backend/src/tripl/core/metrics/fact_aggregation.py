"""Task-free warehouse metric aggregation, spec deduplication, and row-limit guards."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from tripl.core.adapters.base import AggregateSpec, BaseAdapter
from tripl.core.adapters.measure_validator import SqlDialect, requires_measure
from tripl.core.errors import CollectionError
from tripl.core.intervals import get_interval
from tripl.core.metrics.coercion import coerce_bucket, coerce_value
from tripl.core.metrics.fact_conditions import (
    FactOperand,
    fact_operand_measure,
    resolve_fact_operand_query,
    validate_condition_columns,
    validated_measure_column,
)
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import MetricAggregation
from tripl.models.fact_table import FactTable
from tripl.models.scan_config import ScanConfig

# Per-query row ceiling. Every caller must query with ``metric_query_fetch_limit()``
# and pass the rows through ``reject_truncated_rows``. Collection window-deletes
# before it upserts, so a truncated read silently erases rows it never writes back.
# The fetch limit must stay exactly ceiling + 1, or truncation cannot be detected.
METRIC_QUERY_ROW_LIMIT = 100_000


def metric_query_fetch_limit() -> int:
    """The ``LIMIT`` sent to the warehouse: ``METRIC_QUERY_ROW_LIMIT`` plus one probe row."""
    return METRIC_QUERY_ROW_LIMIT + 1


def reject_truncated_rows[RowT](
    rows: Sequence[RowT],
    *,
    what: str,
    chunk_from: datetime | None = None,
    chunk_to: datetime | None = None,
) -> list[RowT]:
    """Fail the chunk rather than write a partial one when the probe row arrives.

    Raises ``CollectionError``, not ``ValueError``: only that is shown to the user
    verbatim.
    """
    if len(rows) > METRIC_QUERY_ROW_LIMIT:
        window = ""
        if chunk_from is not None and chunk_to is not None:
            window = f" for chunk {chunk_from.isoformat()}..{chunk_to.isoformat()}"
        msg = (
            f"{what} reached the metric query row limit ({METRIC_QUERY_ROW_LIMIT})"
            f"{window}; narrow the metric's breakdown or use a shorter replay chunk "
            "interval — collecting it would overwrite the window with partial data"
        )
        raise CollectionError(msg)
    return list(rows)


# Operands with the same key share one aggregate column of a scan.
SpecDedupKey = tuple[MetricAggregation, str | None, str | None]


@dataclass
class SpecRegistry:
    """Deduplicated ``AggregateSpec`` list for one warehouse scan."""

    specs: list[AggregateSpec] = field(default_factory=list)
    _keys: dict[SpecDedupKey, str] = field(default_factory=dict)

    def register(
        self,
        *,
        aggregation: MetricAggregation,
        measure: str | None,
        filter_sql: str | None,
    ) -> str:
        dedup: SpecDedupKey = (aggregation, measure, filter_sql)
        key = self._keys.get(dedup)
        if key is None:
            key = f"k{len(self.specs)}"
            self._keys[dedup] = key
            self.specs.append(
                AggregateSpec(
                    key=key,
                    aggregation=aggregation,
                    column=measure,
                    filter_sql=filter_sql,
                )
            )
        return key

    def key_of(self, spec: AggregateSpec) -> str | None:
        """This scan's key for the aggregate another scan registered as ``spec``."""
        return self._keys.get((spec.aggregation, spec.column, spec.filter_sql))


def aggregate_fact_window(
    adapter: BaseAdapter,
    *,
    fact_table: FactTable,
    operand: FactOperand,
    allowed_columns: set[str],
    dialect: SqlDialect,
    interval_code: str,
    chunk_from: datetime,
    chunk_to: datetime,
) -> dict[datetime, float]:
    """One fact operand's per-bucket values over ``[chunk_from, chunk_to)``.

    ``allowed_columns`` is the caller's introspection of the RAW fact SQL.
    """
    base_query = resolve_fact_operand_query(fact_table, operand, dialect=dialect)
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
    _cols, rows = adapter.get_time_bucketed_multi_aggregate(
        base_query,
        fact_table.timestamp_column,
        interval_code,
        [AggregateSpec("_value", operand.aggregation, measure)],
        chunk_from,
        chunk_to,
        limit=metric_query_fetch_limit(),
    )
    rows = reject_truncated_rows(
        rows,
        what="Fact metric aggregate",
        chunk_from=chunk_from,
        chunk_to=chunk_to,
    )
    values: dict[datetime, float] = {}
    for row in rows:
        cell = row[-1]
        if cell is None:
            # Every measure in the bucket was NULL: an absent bucket, not a zero.
            continue
        values[coerce_bucket(row[0], interval_code)] = coerce_value(cell)
    return values


def collect_distinct_user_series(
    data_source: DataSource,
    *,
    scan_config: ScanConfig,
    user_id_column: str,
    time_from: datetime,
    time_to: datetime,
    connect: Callable[[DataSource], BaseAdapter],
) -> dict[datetime, float]:
    """Collect a per-bucket ``count_distinct(user_id)`` series from the warehouse."""
    if scan_config.time_column is None or scan_config.interval is None:
        return {}

    interval_spec = get_interval(scan_config.interval)
    adapter = connect(data_source)
    try:
        # An empty allowlist DISABLES the column check: adapters fill
        # ``_allowed_columns`` only in ``get_columns``, and
        # ``validate_measure_column`` / ``_validate_column`` skip membership on an
        # empty set. So introspect first, and refuse an empty result.
        columns = adapter.get_columns(scan_config.base_query)
        if not columns:
            msg = (
                "The composition source scan's query returned no columns; the "
                "distinct-user column cannot be validated."
            )
            raise CollectionError(msg)
        allowed_columns = {column.name for column in columns}
        if user_id_column not in allowed_columns:
            msg = (
                f"Distinct-user column {user_id_column!r} is not projected by the "
                "composition source scan's query; set the metric's user_id_column "
                "to one of the columns that scan selects."
            )
            raise CollectionError(msg)
        _cols, rows = adapter.get_time_bucketed_multi_aggregate(
            scan_config.base_query,
            scan_config.time_column,
            interval_spec.code,
            [AggregateSpec("_value", MetricAggregation.count_distinct, user_id_column)],
            time_from,
            time_to,
            limit=metric_query_fetch_limit(),
        )
    finally:
        adapter.close()
    rows = reject_truncated_rows(
        rows,
        what="Distinct-user denominator query",
        chunk_from=time_from,
        chunk_to=time_to,
    )
    return {coerce_bucket(row[0], interval_spec.code): coerce_value(row[-1]) for row in rows}
