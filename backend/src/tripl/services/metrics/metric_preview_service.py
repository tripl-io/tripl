"""Stateless dry-run previews and generated SQL disclosure for catalog metrics.

Previews are optional (never required to save) and persist nothing. Expected
user or warehouse failures (bad SQL, unknown filter, missing measure column,
query error) return HTTP 200 with ``error`` set; auth, missing project, fact
table, or data source, and out-of-scope ids return 4xx.

- ``preview_sql_metric`` validates, dialect-lints, and runs ``get_preview_rows``.
- ``preview_fact_operand`` compiles filters via ``resolve_fact_operand_query``
  and runs a 1-row bounded probe.
- ``preview_metric_series`` dry-runs draft ``fact`` or ``event_composition`` series.
"""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from fastapi import HTTPException
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.adapters import registry as adapter_registry
from tripl.core.adapters.errors import WarehouseCapabilityError
from tripl.core.adapters.measure_validator import (
    SqlDialect,
    dialect_for_db_type,
    lint_dialect_sql,
    requires_measure,
    validate_identifier,
    validate_measure_column,
    validate_select_sql,
)
from tripl.core.adapters.multi_aggregate_sql import (
    compile_time_bucketed_multi_aggregate_sql,
)
from tripl.core.bucketing import floor_to_bucket, to_utc
from tripl.core.errors import CollectionError
from tripl.core.intervals import get_interval
from tripl.core.metrics.coercion import (
    DEFAULT_USER_ID_COLUMN,
    SQL_VALUE_COLUMN,
    coerce_bucket,
    coerce_value,
)
from tripl.core.metrics.composition import evaluate_composition
from tripl.core.metrics.fact_aggregation import (
    SpecRegistry,
    aggregate_fact_window,
    collect_distinct_user_series,
    metric_query_fetch_limit,
)
from tripl.core.metrics.fact_conditions import (
    FactOperand as ResolvedFactOperand,
)
from tripl.core.metrics.fact_conditions import (
    fact_operand_measure,
    operand_from_config,
    resolve_batch_operand,
    resolve_fact_operand_query,
)
from tripl.core.metrics.windows import (
    batch_chunk_interval_code,
    iter_window_chunks,
)
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import MetricComposition, MetricKind, enum_text
from tripl.models.event_metric import EventMetric
from tripl.models.fact_table import FactTable
from tripl.models.metric_definition import MetricDefinition
from tripl.models.scan_config import ScanConfig
from tripl.schemas.metric_definition import (
    EventCompositionMetricDefinition,
    FactMetricDefinition,
    FactOperand,
    FactOperandPreviewResponse,
    MetricGeneratedSqlQuery,
    MetricGeneratedSqlResponse,
    MetricPreviewPoint,
    MetricPreviewRequest,
    MetricPreviewResponse,
    MetricSeriesPreviewRequest,
)
from tripl.services.metrics.fact_table_service import get_fact_table
from tripl.services.metrics.metric_definition_service import (
    _fact_collection_group,
    _verify_composition_refs,
    effective_manual_window,
    get_metric_definition,
)
from tripl.services.projects.project_lookup import resolve_project_id
from tripl.services.scans.data_source_scope import load_project_data_source
from tripl.services.scans.warehouse_failure import (
    FailureKind,
    probe_failure_kind,
    statement_failure_kind,
)

if TYPE_CHECKING:
    from tripl.core.adapters.base import BaseAdapter

logger = logging.getLogger(__name__)

# Preview window: the last N closed interval buckets. Small enough to stay
# interactive, large enough to show the series shape.
PREVIEW_WINDOW_BUCKETS = 50

# A fact draft's series preview runs a warehouse aggregation per operand, and the
# editor re-runs it as filters change — so on a coarse grid it is capped by wall
# clock too: 50 weekly buckets would aggregate most of a year each time. The
# floor keeps a weekly draft drawable as a shape rather than a handful of dots.
FACT_SERIES_PREVIEW_MAX_SPAN = timedelta(days=31)
FACT_SERIES_PREVIEW_MIN_BUCKETS = 8

# Hard row cap (LIMIT) on the wrapped query; the response flags truncation.
PREVIEW_ROW_LIMIT = 200

# A fact operand's dry run is a SYNTAX/SEMANTICS probe, not a data preview: the
# filtered query is executed over a bounded recent window and capped at one row,
# so pointing it at a huge fact table cannot turn into a full scan on a metered
# warehouse (BigQuery bills bytes scanned).
FACT_PREVIEW_WINDOW = timedelta(days=7)
FACT_PREVIEW_ROW_LIMIT = 1

# Generated SQL is a diagnostic response, not an export endpoint. A metric can
# reference a transitive dependency graph and replay windows can split into
# multiple chunks, so cap both dimensions before returning attacker-amplified
# JSON to an authenticated viewer.
MAX_GENERATED_SQL_QUERIES = 100
MAX_GENERATED_SQL_CHARS = 1_000_000
MAX_SAVED_FACT_FILTERS = 100
MAX_SAVED_FACT_FILTER_CHARS = 32768

# Warehouse error strings are trimmed to this many characters so a driver's
# kilobyte-long dump never reaches the client (full context stays in logs).
_ERROR_MESSAGE_MAX_CHARS = 500

# What a dry run says for each kind of warehouse failure it must not quote
# (``services.scans.warehouse_failure``): the driver's own text names the host, the
# port and the user, which an editor may not see.
_FAILURE_MESSAGES: dict[FailureKind, str] = {
    "auth": "The data source rejected the credentials — check its connection settings.",
    "timeout": "The data source did not respond in time.",
    "tls": (
        "The data source's server does not offer TLS, and its connection requires it — "
        "check its SSL mode."
    ),
    "unreachable": "Could not reach the data source — check its host, port, and network.",
}
_CONNECT_FAILED = "Could not connect to the data source — check its connection settings."


class _ConnectFailure(Exception):
    """Opening the warehouse connection failed, so no statement of the user's ran.

    The driver's exception is the ``__cause__``; its text is logged, never shown.
    """


def _connect(ds: DataSource) -> BaseAdapter:
    """``build_adapter``, with a failure to connect marked as one.

    Most drivers connect while the adapter is built, and their failure text is
    about the connection, never about the SQL, so none of it is echoed. A
    ``WarehouseCapabilityError`` is tripl's own sentence and passes through.
    """
    try:
        return adapter_registry.build_adapter(ds)
    except WarehouseCapabilityError:
        raise
    except Exception as exc:
        raise _ConnectFailure from exc


def _connect_and_probe(ds: DataSource) -> BaseAdapter:
    """:func:`_connect`, then the adapter's connection probe, both marked the same way.

    The distinct-user collector probes before it queries. The probe runs no
    statement of the user's, and a driver that connects lazily reaches the
    warehouse for the first time there, so its failure is a failure to connect.
    """
    adapter = _connect(ds)
    try:
        adapter.test_connection()
    except WarehouseCapabilityError:
        adapter.close()
        raise
    except Exception as exc:
        adapter.close()
        raise _ConnectFailure from exc
    return adapter


def _trimmed_error(exc: Exception) -> str:
    """A user-safe, bounded error message: str(exc) only, never a traceback."""
    text = str(exc).strip() or exc.__class__.__name__
    if len(text) > _ERROR_MESSAGE_MAX_CHARS:
        return text[:_ERROR_MESSAGE_MAX_CHARS] + "…"
    return text


def _warehouse_error_message(exc: Exception) -> str:
    """Return a user-safe message for a warehouse failure during a dry run.

    Surfaces ``WarehouseCapabilityError`` verbatim, maps ``_ConnectFailure`` via
    ``probe_failure_kind`` (hiding driver text), and trims statement errors
    unless ``statement_failure_kind`` marks them auth, timeout, TLS, or network.
    """
    if isinstance(exc, WarehouseCapabilityError):
        return _trimmed_error(exc)
    if isinstance(exc, _ConnectFailure):
        kind = probe_failure_kind(exc.__cause__ or exc)
        return _CONNECT_FAILED if kind is None else _FAILURE_MESSAGES[kind]
    kind = statement_failure_kind(exc)
    return _trimmed_error(exc) if kind is None else _FAILURE_MESSAGES[kind]


def _error_response(message: str, *, columns: list[str] | None = None) -> MetricPreviewResponse:
    return MetricPreviewResponse(
        columns=columns or [],
        points=[],
        point_count=0,
        truncated=False,
        error=message,
    )


def _fact_error_response(
    message: str, *, columns: list[str] | None = None
) -> FactOperandPreviewResponse:
    return FactOperandPreviewResponse(columns=columns or [], row_count=0, error=message)


def _run_preview_query(
    ds: DataSource,
    sql: str,
    *,
    limit: int,
    time_column: str,
    time_from: datetime,
    time_to: datetime,
) -> tuple[list[str], list[tuple[object, ...]]]:
    """Open a sync adapter, run the wrapped SELECT, and return ``(columns, rows)``.

    Built and closed per call on a worker thread via ``asyncio.to_thread``;
    ``build_adapter`` applies the data source's ``timeout_seconds``.
    """
    adapter = _connect(ds)
    try:
        return adapter.get_preview_rows(
            sql,
            limit=limit,
            time_column=time_column,
            time_from=time_from,
            time_to=time_to,
        )
    finally:
        with contextlib.suppress(Exception):
            adapter.close()


#: Dialects whose generated window literal depends on the time column's native type.
_NATIVE_TIME_TYPE_ENGINES = {
    "bigquery": "BigQuery",
    "databricks": "Databricks",
    "snowflake": "Snowflake",
    "trino": "Trino",
    "athena": "Athena",
}


def _saved_fact_column_types(fact_table: FactTable, data_source: DataSource) -> dict[str, str]:
    """Return the saved native type map for side-effect-free SQL disclosure.

    Raises ``ValueError`` if ``columns`` is empty (preventing vacuous
    allowlists) or if a ``_NATIVE_TIME_TYPE_ENGINES`` table lacks a recorded
    ``native_type`` on ``timestamp_column`` (preventing wrong window literals).
    """
    columns = [column for column in (fact_table.columns or []) if isinstance(column, Mapping)]
    column_types = {
        str(column["name"]): str(column.get("native_type") or column.get("type") or "")
        for column in columns
        if column.get("name")
    }
    if not column_types:
        # An empty map becomes an empty column allowlist downstream, and an empty
        # allowlist is exactly what makes a membership check vacuous. The batch
        # resolver does refuse it, but that guard lives in another module — say so
        # here, for every dialect, rather than depend on remembering that.
        msg = (
            "Re-preview and save this fact table before viewing generated SQL; "
            "its columns have not been recorded yet."
        )
        raise ValueError(msg)
    if str(data_source.db_type) in _NATIVE_TIME_TYPE_ENGINES:
        timestamp_column = next(
            (column for column in columns if column.get("name") == fact_table.timestamp_column),
            None,
        )
        if timestamp_column is None or not timestamp_column.get("native_type"):
            engine = _NATIVE_TIME_TYPE_ENGINES[str(data_source.db_type)]
            msg = (
                f"Re-preview and save this {engine} fact table before viewing generated SQL; "
                "its native timestamp type has not been recorded yet."
            )
            raise ValueError(msg)
    return column_types


async def _load_project_fact_table(
    session: AsyncSession, slug: str, fact_table_id: uuid.UUID
) -> FactTable:
    """Load a project fact table, converting 404 into ``ValueError``.

    Lets ``get_saved_fact_metric_sql`` report a missing operand fact table as a
    422 naming the metric rather than a 404 claiming the metric does not exist.
    The caller has already verified ``slug`` via ``get_metric_definition``.
    """
    try:
        return await get_fact_table(session, slug, fact_table_id)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        msg = f"fact table {fact_table_id} is no longer in this project"
        raise ValueError(msg) from exc


def _ensure_generated_sql_query_capacity(query_count: int) -> None:
    if query_count >= MAX_GENERATED_SQL_QUERIES:
        raise HTTPException(
            status_code=422,
            detail=(
                "Generated SQL exceeds the 100-statement preview limit. "
                "Reduce the metric dependency graph or replay window."
            ),
        )


def _consume_generated_sql_size(current_chars: int, sql: str) -> int:
    next_chars = current_chars + len(sql)
    if next_chars > MAX_GENERATED_SQL_CHARS:
        raise HTTPException(
            status_code=422,
            detail=(
                "Generated SQL exceeds the 1,000,000-character preview limit. "
                "Reduce the fact query, filters, or replay window."
            ),
        )
    return next_chars


def _ensure_generated_sql_compile_budget(
    *, current_chars: int, base_query: str, filter_sqls: list[str | None]
) -> None:
    """Reject oversized aggregate inputs before constructing a large SQL string."""
    # The compiler repeats each filter once and adds bounded syntax/aliases per
    # aggregate. This conservative estimate blocks huge stored legacy filters or
    # base queries before string assembly; the exact post-build limit remains the
    # final guard.
    estimated_chars = (
        current_chars
        + len(base_query)
        + sum(len(filter_sql or "") for filter_sql in filter_sqls)
        + 512 * len(filter_sqls)
    )
    if estimated_chars > MAX_GENERATED_SQL_CHARS:
        raise HTTPException(
            status_code=422,
            detail=(
                "Generated SQL inputs exceed the 1,000,000-character preview limit. "
                "Reduce the fact query, filters, or dependency graph."
            ),
        )


def _ensure_saved_fact_filter_input_budget(
    fact_table: FactTable,
    *,
    operand_filter_sql: str | None,
    named_filter_count: int,
    condition_count: int,
) -> None:
    """Guard legacy rows before their filter strings are combined into a copy."""
    raw_filters = fact_table.row_filters or []
    if (
        len(raw_filters) > MAX_SAVED_FACT_FILTERS
        or named_filter_count > MAX_SAVED_FACT_FILTERS
        or condition_count > MAX_SAVED_FACT_FILTERS
    ):
        raise ValueError("Fact metric filters exceed the 100-item preview limit")
    if operand_filter_sql is not None and len(operand_filter_sql) > MAX_SAVED_FACT_FILTER_CHARS:
        raise ValueError("Fact metric filter SQL exceeds the 32,768-character preview limit")
    for raw_filter in raw_filters:
        if not isinstance(raw_filter, Mapping):
            continue
        raw_sql = raw_filter.get("sql")
        if isinstance(raw_sql, str) and len(raw_sql) > MAX_SAVED_FACT_FILTER_CHARS:
            raise ValueError("Fact table filter SQL exceeds the 32,768-character preview limit")


async def preview_sql_metric(
    session: AsyncSession, slug: str, data: MetricPreviewRequest
) -> MetricPreviewResponse:
    """Validate and execute a draft SQL metric over the last ``PREVIEW_WINDOW_BUCKETS`` buckets.

    Both window edges sit on bucket boundaries. At most ``PREVIEW_ROW_LIMIT`` rows are read.
    As in ``_collect_sql``, rows are floored to buckets, a later row overwrites an earlier
    one, and a ``NULL`` value is a gap. Nothing is persisted.
    """
    project_id = await resolve_project_id(session, slug)  # 404 for an unknown project
    # Scope to ``project_id`` so an editor cannot query another project's data
    # source by UUID. Matches the metric save path's check and not-found error.
    ds = await load_project_data_source(session, project_id, data.data_source_id)

    value_column = data.value_column or SQL_VALUE_COLUMN
    try:
        validate_identifier(data.time_column)
        if data.value_column is not None:
            validate_identifier(data.value_column)
        safe_sql = validate_select_sql(
            data.sql, value_column=value_column, time_column=data.time_column
        )
        dialect = dialect_for_db_type(ds.db_type)
    except ValueError as exc:
        return _error_response(str(exc))

    # Dialect lint, after the read-only gate and never instead of it. It names the
    # unsupported function and the form to use, where the warehouse would return only
    # its driver error. The save path refuses the same SQL with the same message.
    mismatch = lint_dialect_sql(safe_sql, dialect)
    if mismatch is not None:
        return _error_response(mismatch)

    delta = get_interval(data.interval.value).delta
    # Bucket-aligned edges, as the collector's windows are: whole buckets only.
    time_to = floor_to_bucket(datetime.now(UTC), data.interval.value)
    time_from = time_to - PREVIEW_WINDOW_BUCKETS * delta

    try:
        columns, rows = await asyncio.to_thread(
            _run_preview_query,
            ds,
            safe_sql,
            limit=PREVIEW_ROW_LIMIT,
            time_column=data.time_column,
            time_from=time_from,
            time_to=time_to,
        )
    except Exception as exc:  # warehouse failures are user-facing
        logger.exception("Metric SQL preview failed for data source %s", ds.id)
        return _error_response(_warehouse_error_message(exc))

    index_by_name = {name: index for index, name in enumerate(columns)}
    missing = [column for column in (data.time_column, value_column) if column not in index_by_name]
    if missing:
        names = ", ".join(repr(column) for column in missing)
        return _error_response(
            f"Query result does not include the required column(s): {names}",
            columns=list(columns),
        )

    time_index = index_by_name[data.time_column]
    value_index = index_by_name[value_column]
    # A NULL value cell is a gap, not an error — the same reading ``_collect_sql``
    # gives it — so the preview must drop the bucket rather than render CPython's
    # "float() argument must be ... not 'NoneType'" at the user. The except still
    # owns a genuinely non-numeric cell (a value column projected as text).
    values: dict[datetime, float | None] = {}
    try:
        for row in rows:
            bucket = coerce_bucket(row[time_index], data.interval)
            cell = row[value_index]
            values[bucket] = None if cell is None else coerce_value(cell)
    except (TypeError, ValueError) as exc:
        return _error_response(_trimmed_error(exc), columns=list(columns))

    points = [
        MetricPreviewPoint(bucket=bucket, value=value)
        for bucket, value in sorted(values.items())
        if value is not None
    ]
    return MetricPreviewResponse(
        columns=list(columns),
        points=points,
        point_count=len(points),
        truncated=len(rows) >= PREVIEW_ROW_LIMIT,
        error=None,
    )


async def preview_fact_operand(
    session: AsyncSession, slug: str, data: FactOperand
) -> FactOperandPreviewResponse:
    """Compile and execute a bounded 1-row probe for a draft ``FactOperand``.

    Uses ``operand_from_config`` and ``resolve_fact_operand_query`` so previewed
    SQL matches collection without weakening ``FactOperand``'s read-only filter
    gates, and validates the measure column against returned columns.
    """
    # Project-scoped: 404 for an unknown project or a fact table in another one.
    fact_table = await get_fact_table(session, slug, data.fact_table_id)
    if fact_table.data_source_id is None:
        return _fact_error_response(
            "This fact table has no data source bound; bind one before previewing filters."
        )
    ds = await load_project_data_source(session, fact_table.project_id, fact_table.data_source_id)

    try:
        dialect = dialect_for_db_type(ds.db_type)
        operand = operand_from_config(data.to_config())
        base_query = resolve_fact_operand_query(fact_table, operand, dialect=dialect)
    except (CollectionError, ValueError) as exc:
        # Compile-time rejections (unknown named filter, unsupported operator,
        # unquotable value). tripl-authored messages — safe verbatim.
        return _fact_error_response(_trimmed_error(exc))

    time_to = datetime.now(UTC)
    time_from = time_to - FACT_PREVIEW_WINDOW
    try:
        columns, rows = await asyncio.to_thread(
            _run_preview_query,
            ds,
            base_query,
            limit=FACT_PREVIEW_ROW_LIMIT,
            time_column=fact_table.timestamp_column,
            time_from=time_from,
            time_to=time_to,
        )
    except Exception as exc:  # warehouse failures are user-facing
        logger.exception("Fact operand preview failed for fact table %s", fact_table.id)
        return _fact_error_response(_warehouse_error_message(exc))

    if requires_measure(operand.aggregation):
        measure = fact_operand_measure(operand)
        if measure is None:
            return _fact_error_response(
                f"Aggregation {operand.aggregation.value!r} requires a "
                "measure column / distinct column.",
                columns=list(columns),
            )
        if not columns:
            # Mirrors the collector: an empty allowlist makes
            # ``validate_measure_column`` skip its membership check, so an empty
            # column list must fail loudly rather than silently pass.
            return _fact_error_response(
                "The filtered fact query returned no columns; the measure column "
                "cannot be validated.",
                columns=list(columns),
            )
        try:
            validate_measure_column(measure, set(columns))
        except ValueError as exc:
            return _fact_error_response(_trimmed_error(exc), columns=list(columns))

    return FactOperandPreviewResponse(columns=list(columns), row_count=len(rows), error=None)


def _series_response(values: Mapping[datetime, float | None]) -> MetricPreviewResponse:
    """Points from a composed series; a ``None`` bucket (divide-by-zero) is a gap."""
    points = [
        MetricPreviewPoint(bucket=bucket, value=value)
        for bucket, value in sorted(values.items())
        if value is not None
    ]
    return MetricPreviewResponse(
        columns=[], points=points, point_count=len(points), truncated=False, error=None
    )


def fact_series_preview_window(interval_code: str, *, now: datetime) -> tuple[datetime, datetime]:
    """Return bucket-aligned ``[time_from, time_to)`` for a fact series preview.

    Both edges sit on the bucket grid, so the still-open bucket is excluded. The span is
    ``PREVIEW_WINDOW_BUCKETS`` buckets, capped at ``FACT_SERIES_PREVIEW_MAX_SPAN``.
    ``FACT_SERIES_PREVIEW_MIN_BUCKETS`` wins over the cap, so a weekly draft spans 8 weeks.
    """
    delta = get_interval(interval_code).delta
    buckets = max(
        FACT_SERIES_PREVIEW_MIN_BUCKETS,
        min(PREVIEW_WINDOW_BUCKETS, FACT_SERIES_PREVIEW_MAX_SPAN // delta),
    )
    time_to = floor_to_bucket(now, interval_code)
    return time_to - buckets * delta, time_to


def _run_fact_series(
    targets: list[tuple[ResolvedFactOperand, FactTable, DataSource, SqlDialect]],
    *,
    interval_code: str,
    time_from: datetime,
    time_to: datetime,
) -> list[dict[datetime, float]]:
    """Aggregate each operand over one window with the collector's guards.

    Runs in a worker thread (sync warehouse drivers). Each operand introspects
    the RAW fact SQL on its own adapter, so columns are checked against what the
    warehouse returns today, not against what was recorded at save time.
    """
    series: list[dict[datetime, float]] = []
    for operand, fact_table, ds, dialect in targets:
        adapter = _connect(ds)
        try:
            allowed_columns = {column.name for column in adapter.get_columns(fact_table.sql)}
            values = aggregate_fact_window(
                adapter,
                fact_table=fact_table,
                operand=operand,
                allowed_columns=allowed_columns,
                dialect=dialect,
                interval_code=interval_code,
                chunk_from=time_from,
                chunk_to=time_to,
            )
        finally:
            with contextlib.suppress(Exception):
                adapter.close()
        series.append(values)
    return series


async def _preview_fact_series(
    session: AsyncSession, slug: str, project_id: uuid.UUID, data: FactMetricDefinition
) -> MetricPreviewResponse:
    """Dry-run a ``fact`` draft: one bucketed aggregate per operand, then compose."""
    config = data.to_definition_values()["config"]
    assert isinstance(config, dict)
    is_ratio = data.composition is MetricComposition.ratio
    if is_ratio:
        raw_operands: list[Mapping[str, object]] = [config["numerator"], config["denominator"]]
    else:
        assert data.fact_table_id is not None and data.aggregation is not None
        raw_operands = [
            {
                **config,
                "fact_table_id": str(data.fact_table_id),
                "aggregation": data.aggregation.value,
            }
        ]

    targets: list[tuple[ResolvedFactOperand, FactTable, DataSource, SqlDialect]] = []
    for raw in raw_operands:
        try:
            operand = operand_from_config(raw)
        except (CollectionError, ValueError) as exc:
            return _error_response(_trimmed_error(exc))
        # Project-scoped: 404 for a fact table in another project.
        fact_table = await get_fact_table(session, slug, operand.fact_table_id)
        if fact_table.data_source_id is None:
            return _error_response(
                f"Fact table {fact_table.display_name!r} has no data source bound; "
                "bind one before previewing."
            )
        ds = await load_project_data_source(session, project_id, fact_table.data_source_id)
        try:
            dialect = dialect_for_db_type(ds.db_type)
            resolve_fact_operand_query(fact_table, operand, dialect=dialect)
        except (CollectionError, ValueError) as exc:
            return _error_response(_trimmed_error(exc))
        targets.append((operand, fact_table, ds, dialect))

    interval_code = data.interval.value
    time_from, time_to = fact_series_preview_window(interval_code, now=datetime.now(UTC))
    try:
        series = await asyncio.to_thread(
            _run_fact_series,
            targets,
            interval_code=interval_code,
            time_from=time_from,
            time_to=time_to,
        )
    except CollectionError as exc:
        # tripl-authored: a measure or condition column the query no longer
        # returns, a truncated window.
        return _error_response(_trimmed_error(exc))
    except Exception as exc:  # warehouse failures are user-facing
        logger.exception("Fact metric series preview failed in project %s", project_id)
        return _error_response(_warehouse_error_message(exc))

    if is_ratio:
        values = evaluate_composition(
            MetricComposition.ratio, numerator=series[0], denominator=series[1]
        )
    else:
        values = dict(series[0])
    return _series_response(values)


def _event_metric_condition(
    event_id: uuid.UUID | None, event_type_id: uuid.UUID | None
) -> ColumnElement[bool] | None:
    """The scope ``_read_event_metric_series`` reads: per-event, else per-type rows."""
    if event_id is not None:
        return EventMetric.event_id == event_id
    if event_type_id is not None:
        return EventMetric.event_type_id == event_type_id
    return None


async def _read_event_series_window(
    session: AsyncSession,
    condition: ColumnElement[bool],
    *,
    scan_config_id: uuid.UUID,
    floor: datetime,
) -> dict[datetime, float]:
    """Read one scan grid's event counts from ``floor`` onward.

    Bounded preview variant of ``_read_event_metric_series`` returning a
    UTC bucket-to-count map for ``PREVIEW_WINDOW_BUCKETS``.
    """
    rows = (
        await session.execute(
            select(EventMetric.bucket, EventMetric.count).where(
                condition,
                EventMetric.scan_config_id == scan_config_id,
                EventMetric.bucket >= floor,
            )
        )
    ).all()
    return {to_utc(bucket): float(count) for bucket, count in rows}


def _run_distinct_user_series(
    data_source: DataSource,
    *,
    scan_config: ScanConfig,
    user_id_column: str,
    time_from: datetime,
    time_to: datetime,
) -> dict[datetime, float]:
    return collect_distinct_user_series(
        data_source,
        scan_config=scan_config,
        user_id_column=user_id_column,
        time_from=time_from,
        time_to=time_to,
        connect=_connect_and_probe,
    )


async def _preview_event_composition_series(
    session: AsyncSession, project_id: uuid.UUID, data: EventCompositionMetricDefinition
) -> MetricPreviewResponse:
    """Compose a draft from stored event counts on the numerator's newest scan grid.

    Breaks ties by scan id. Runs no warehouse query except the bounded
    distinct-user denominator query for ``per_distinct_user``.
    """
    # The save path's own 422 for an event or event type outside the project:
    # without it a preview would read another project's counts by id.
    await _verify_composition_refs(session, project_id, data)
    numerator_condition = _event_metric_condition(
        data.numerator_event_id, data.numerator_event_type_id
    )
    if numerator_condition is None:  # pragma: no cover - the schema requires a numerator
        return _error_response("Pick an event to count.")

    heads = (
        await session.execute(
            select(EventMetric.scan_config_id, func.max(EventMetric.bucket))
            .join(ScanConfig, ScanConfig.id == EventMetric.scan_config_id)
            .where(
                numerator_condition,
                ScanConfig.project_id == project_id,
                ScanConfig.interval.is_not(None),
            )
            .group_by(EventMetric.scan_config_id)
        )
    ).all()
    candidates = [
        (to_utc(head), scan_config_id) for scan_config_id, head in heads if head is not None
    ]
    if not candidates:
        return _error_response(
            "No counts have been collected for this event yet. They appear after the "
            "next scan that tracks it."
        )
    head, scan_config_id = max(candidates, key=lambda item: (item[0], str(item[1])))
    scan_config = await session.get(ScanConfig, scan_config_id)
    if scan_config is None or scan_config.interval is None:  # pragma: no cover - joined above
        return _error_response("The scan these counts came from no longer exists.")
    interval_code = enum_text(scan_config.interval)
    delta = get_interval(interval_code).delta
    floor = head - delta * (PREVIEW_WINDOW_BUCKETS - 1)

    numerator = await _read_event_series_window(
        session, numerator_condition, scan_config_id=scan_config_id, floor=floor
    )
    composition = data.composition
    if composition is MetricComposition.single:
        return _series_response(evaluate_composition(composition, numerator=numerator))
    if composition is MetricComposition.ratio:
        denominator_condition = _event_metric_condition(
            data.denominator_event_id, data.denominator_event_type_id
        )
        denominator = (
            await _read_event_series_window(
                session, denominator_condition, scan_config_id=scan_config_id, floor=floor
            )
            if denominator_condition is not None
            else {}
        )
        return _series_response(
            evaluate_composition(composition, numerator=numerator, denominator=denominator)
        )

    # per_distinct_user: the warehouse distinct-user count over the numerator's
    # range, the bound ``_compose_grid_region`` puts on the same query.
    if not numerator:
        return _series_response({})
    data_source = await load_project_data_source(session, project_id, scan_config.data_source_id)
    try:
        distinct = await asyncio.to_thread(
            _run_distinct_user_series,
            data_source,
            scan_config=scan_config,
            user_id_column=data.user_id_column or DEFAULT_USER_ID_COLUMN,
            time_from=min(numerator),
            time_to=max(numerator) + delta,
        )
    except CollectionError as exc:
        return _error_response(_trimmed_error(exc))
    except Exception as exc:  # warehouse failures are user-facing
        logger.exception("Distinct-user preview failed for scan config %s", scan_config.id)
        return _error_response(_warehouse_error_message(exc))
    return _series_response(
        evaluate_composition(composition, numerator=numerator, denominator=distinct)
    )


async def preview_metric_series(
    session: AsyncSession, slug: str, data: MetricSeriesPreviewRequest
) -> MetricPreviewResponse:
    """Dry-run a draft ``fact`` or ``event_composition`` metric without persisting.

    Calls the collector's functions over a bounded preview window without
    breakdowns. Returns 200 with ``error`` on user or warehouse errors, 404 for
    missing project, fact table, or data source, and 422 for out-of-project refs.
    """
    project_id = await resolve_project_id(session, slug)
    if isinstance(data, FactMetricDefinition):
        return await _preview_fact_series(session, slug, project_id, data)
    return await _preview_event_composition_series(session, project_id, data)


async def get_saved_fact_metric_sql(
    session: AsyncSession,
    slug: str,
    metric_id: uuid.UUID,
) -> MetricGeneratedSqlResponse:
    """Compile the primary dependency-batch SQL statements for a saved fact metric.

    Connects to no warehouse and executes nothing. Expands ``_fact_collection_group``,
    builds ``SpecRegistry`` aggregates, chunks ``effective_manual_window``, and
    uses the collection SQL builders with ``metric_query_fetch_limit()``.
    """
    metric = await get_metric_definition(session, slug, metric_id)
    kind = metric.kind if isinstance(metric.kind, MetricKind) else MetricKind(metric.kind)
    if kind is not MetricKind.fact:
        raise HTTPException(
            status_code=400,
            detail="Generated batch SQL is available for fact metrics only",
        )

    dependency_group = await _fact_collection_group(session, metric)
    by_interval: dict[str, list[MetricDefinition]] = {}
    for definition in dependency_group:
        if definition.interval is None:
            raise HTTPException(
                status_code=422,
                detail=f"Metric {definition.name!r} in the collection batch has no interval",
            )
        by_interval.setdefault(str(definition.interval), []).append(definition)

    queries: list[MetricGeneratedSqlQuery] = []
    generated_sql_chars = 0
    saved_column_types: dict[uuid.UUID, dict[str, str]] = {}
    saved_fact_tables: dict[uuid.UUID, FactTable] = {}
    for interval_code, raw_definitions in by_interval.items():
        definitions = sorted(raw_definitions, key=lambda definition: str(definition.id))
        registries: dict[uuid.UUID, SpecRegistry] = {}
        fact_tables: dict[uuid.UUID, FactTable] = {}
        data_sources: dict[uuid.UUID, DataSource] = {}
        metric_ids_by_fact: dict[uuid.UUID, set[uuid.UUID]] = {}

        for definition in definitions:
            config = dict(definition.config or {})
            composition = (
                definition.composition
                if isinstance(definition.composition, MetricComposition)
                else MetricComposition(definition.composition or MetricComposition.single.value)
            )
            raw_operands: list[Mapping[str, object]] = []
            if composition is MetricComposition.ratio:
                for role in ("numerator", "denominator"):
                    raw = config.get(role)
                    if not isinstance(raw, Mapping):
                        raise HTTPException(
                            status_code=422,
                            detail=(
                                f"Metric {definition.name!r} in the collection batch "
                                f"has no valid {role} operand"
                            ),
                        )
                    raw_operands.append(raw)
            elif definition.fact_table_id is not None and definition.aggregation is not None:
                raw_operands.append(
                    {
                        **config,
                        "fact_table_id": str(definition.fact_table_id),
                        "aggregation": enum_text(definition.aggregation),
                    }
                )
            else:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"Metric {definition.name!r} in the collection batch has no valid operand"
                    ),
                )

            try:
                for raw in raw_operands:
                    operand = operand_from_config(raw)
                    # Metrics land in one batch precisely BECAUSE they share fact
                    # tables, so the same table is reached once per metric here. Cache
                    # it like the data sources and column types below do
                    # (``get_fact_table`` costs two round trips: the slug lookup plus
                    # the table select).
                    fact_table = saved_fact_tables.get(operand.fact_table_id)
                    if fact_table is None:
                        # Use ``_load_project_fact_table`` (not ``get_fact_table``)
                        # so a missing ratio-operand fact table raises ``ValueError``
                        # and becomes a 422 naming the metric rather than a 404.
                        fact_table = await _load_project_fact_table(
                            session, slug, operand.fact_table_id
                        )
                        saved_fact_tables[operand.fact_table_id] = fact_table
                    _ensure_saved_fact_filter_input_budget(
                        fact_table,
                        operand_filter_sql=operand.filter_sql,
                        named_filter_count=len(operand.row_filters),
                        condition_count=len(operand.conditions),
                    )
                    if fact_table.data_source_id is None:
                        raise ValueError("Fact table has no data source bound")
                    data_source = data_sources.get(fact_table.data_source_id)
                    if data_source is None:
                        data_source = await session.scalar(
                            select(DataSource).where(DataSource.id == fact_table.data_source_id)
                        )
                        if data_source is None:
                            raise ValueError("Data source not found")
                        data_sources[fact_table.data_source_id] = data_source

                    column_types = saved_column_types.get(fact_table.id)
                    if column_types is None:
                        column_types = _saved_fact_column_types(fact_table, data_source)
                        saved_column_types[fact_table.id] = column_types
                    allowed_columns = set(column_types)
                    measure, filter_sql = resolve_batch_operand(
                        operand,
                        fact_table=fact_table,
                        allowed_columns=allowed_columns,
                        dialect=dialect_for_db_type(data_source.db_type),
                    )
                    registry = registries.setdefault(fact_table.id, SpecRegistry())
                    registry.register(
                        aggregation=operand.aggregation,
                        measure=measure,
                        filter_sql=filter_sql,
                    )
                    fact_tables[fact_table.id] = fact_table
                    metric_ids_by_fact.setdefault(fact_table.id, set()).add(definition.id)
            except (CollectionError, ValueError) as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"Metric {definition.name!r} in the collection batch: {exc}",
                ) from exc

        # Use ``effective_manual_window`` per interval group (matching
        # ``_run_fact_metrics_batch``) so a lagging metric's wider resume window
        # is reflected in the disclosed SQL time literals.
        time_from, time_to = await effective_manual_window(
            session, definitions=definitions, interval_code=interval_code
        )
        chunks = iter_window_chunks(
            time_from,
            time_to,
            interval_delta=get_interval(interval_code).delta,
            chunk_interval_code=batch_chunk_interval_code(definitions),
        )
        for chunk_from, chunk_to in chunks:
            for fact_table_id, registry in registries.items():
                _ensure_generated_sql_query_capacity(len(queries))
                metric_ids = metric_ids_by_fact[fact_table_id]
                fact_table = fact_tables[fact_table_id]
                data_source_id = fact_table.data_source_id
                assert data_source_id is not None
                data_source = data_sources[data_source_id]
                column_types = saved_column_types[fact_table.id]
                _ensure_generated_sql_compile_budget(
                    current_chars=generated_sql_chars,
                    base_query=fact_table.sql,
                    filter_sqls=[spec.filter_sql for spec in registry.specs],
                )
                try:
                    _columns, sql = compile_time_bucketed_multi_aggregate_sql(
                        db_type=str(data_source.db_type),
                        base_query=fact_table.sql,
                        time_column=fact_table.timestamp_column,
                        interval=interval_code,
                        specs=registry.specs,
                        time_from=chunk_from,
                        time_to=chunk_to,
                        column_types=column_types,
                        # Use ``metric_query_fetch_limit()`` (ceiling + 1 probe
                        # row for ``reject_truncated_rows``) so the disclosed
                        # LIMIT matches what collection executes.
                        limit=metric_query_fetch_limit(),
                    )
                except ValueError as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from exc
                generated_sql_chars = _consume_generated_sql_size(generated_sql_chars, sql)
                queries.append(
                    MetricGeneratedSqlQuery(
                        label=f"{fact_table.display_name} · {interval_code}",
                        fact_table_id=fact_table.id,
                        fact_table_name=fact_table.display_name,
                        interval=interval_code,
                        window_from=chunk_from,
                        window_to=chunk_to,
                        metric_ids=sorted(metric_ids, key=str),
                        sql=sql,
                    )
                )
    return MetricGeneratedSqlResponse(queries=queries, breakdown_queries_omitted=True)
