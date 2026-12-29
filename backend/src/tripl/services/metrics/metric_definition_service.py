import logging
import uuid
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum
from uuid import UUID

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import ColumnElement, and_, func, or_, select, text
from sqlalchemy import delete as sql_delete
from sqlalchemy import update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.adapters.measure_validator import (
    SqlDialect,
    dialect_for_db_type,
    lint_dialect_sql,
    quote_sql_literal,
)
from tripl.core.bucketing import floor_to_bucket, to_utc
from tripl.core.collection_progress import collection_progress_to, latest_settled_at
from tripl.core.collection_schedule import (
    METRIC_DEFINITION_DISPATCH_ADVISORY_LOCK_KEY,
    metric_collection_in_progress,
    metric_definition_cooldown_until,
)
from tripl.core.intervals import get_interval
from tripl.core.metrics.windows import (
    DEFAULT_COLLECTION_BUCKETS,
    compute_manual_collect_window,
)
from tripl.jobs.catalog import COLLECT_FACT_METRICS_BATCH, COLLECT_METRIC_DEFINITIONS
from tripl.jobs.queue import enqueue_now
from tripl.metric_grid import MetricGrid, grid_population_filter, metric_grid_stmt, metric_grids
from tripl.metric_monitoring import is_metric_monitored
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import MetricComposition, MetricKind, MetricScopeType, MetricStatus
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.fact_table import FactTable
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import COLLECTION_STATUS_RUNNING, MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.metric_value_breakdown import MetricValueBreakdown
from tripl.models.project import Project
from tripl.schemas.event_metric import MetricSignalResponse
from tripl.schemas.metric_definition import (
    EventCompositionMetricCreate,
    EventCompositionMetricDefinition,
    FactCondition,
    FactMetricCreate,
    FactMetricDefinition,
    FactOperand,
    MetricCollectNowResponse,
    MetricDefinitionBulkUpdate,
    MetricDefinitionConfigUpdate,
    MetricDefinitionCreate,
    MetricDefinitionDetailResponse,
    MetricDefinitionListItem,
    MetricDefinitionMove,
    MetricDefinitionReorder,
    MetricDefinitionUpdate,
    SqlMetricCreate,
    SqlMetricDefinition,
)
from tripl.services.alerting.alerting_destinations import drop_deleted_metric_from_rule_filters
from tripl.services.alerting.rule_state_closing import (
    close_metric_rule_states,
    project_has_scheduled_scan,
)
from tripl.services.metrics.fact_table_dependents import metric_fact_table_ids, metric_operands
from tripl.services.metrics.metrics_service import (
    _get_project_recent_signal_window,
    _signal_from_anomaly,
)
from tripl.services.notifications import subscription_service
from tripl.services.projects.owner_membership import require_project_member_owners
from tripl.services.projects.project_lookup import resolve_project_id
from tripl.services.scans.data_source_scope import load_project_data_source
from tripl.services.scans.source_freshness import load_metric_settling_delays
from tripl.services.search.search_service import reindex_main_branch
from tripl.services.signals.anomaly_lock import lock_project_anomalies_for_request
from tripl.services.signals.monitoring_utils import (
    classify_signal_state,
    scan_interval_to_timedelta,
)
from tripl.services.signals.open_signals import latest_metric_anomalies

logger = logging.getLogger(__name__)

# Defensive cap on the list query; realistic projects have well under this many
# metric definitions.
_LIST_HARD_CAP = 1000

# Ceiling on how many metrics ONE "collect now" click may sweep into its shared
# batch. The fact-table dependency closure is transitive, so without this a click
# on a metric in a long ratio chain can mark most of a project RUNNING and hand a
# single worker task more work than its soft_time_limit allows. Metrics past the
# cap simply stay on the scheduler. The generated-SQL preview relies on it to
# bound how many aggregates and metric ids one statement carries.
MAX_MANUAL_COLLECT_GROUP = 25

# Number of trailing values returned per metric for the catalog sparkline.
_SPARK_POINTS = 20

_PATTERN_CONDITION_OPERATORS = frozenset({"contains", "not_contains", "like", "not_like"})
_BOOLEAN_CONDITION_OPERATORS = frozenset(
    {"eq", "ne", "in", "not_in", "is_null", "is_not_null", "is_true", "is_false"}
)


async def _verify_composition_refs(
    session: AsyncSession,
    project_id: uuid.UUID,
    data: EventCompositionMetricDefinition,
) -> None:
    """Raise 422 if any referenced event or event type is outside ``project_id``."""
    event_ids = {
        ref for ref in (data.numerator_event_id, data.denominator_event_id) if ref is not None
    }
    event_type_ids = {
        ref
        for ref in (data.numerator_event_type_id, data.denominator_event_type_id)
        if ref is not None
    }
    if event_ids:
        found = await session.scalar(
            select(func.count(Event.id)).where(
                Event.project_id == project_id, Event.id.in_(event_ids)
            )
        )
        if (found or 0) != len(event_ids):
            raise HTTPException(
                status_code=422, detail="One or more referenced events do not exist in the project"
            )
    if event_type_ids:
        found = await session.scalar(
            select(func.count(EventType.id)).where(
                EventType.project_id == project_id, EventType.id.in_(event_type_ids)
            )
        )
        if (found or 0) != len(event_type_ids):
            raise HTTPException(
                status_code=422,
                detail="One or more referenced event types do not exist in the project",
            )


async def _verify_fact_operand(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    fact_table_id: uuid.UUID,
    measure_column: str | None,
    distinct_column: str | None,
    row_filters: list[str],
    conditions: list[FactCondition],
    role: str,
) -> None:
    """Validate one fact operand against its fact table in ``project_id``.

    The table and every named column must exist, and conditions must fit their column
    types. Each ``row_filters`` entry must name a stored filter. ``filter_sql`` is not
    checked here: the schema validates it.
    """
    fact_table = await session.get(FactTable, fact_table_id)
    if fact_table is None or fact_table.project_id != project_id:
        raise HTTPException(
            status_code=422,
            detail=f"{role}: referenced fact table does not exist in the project",
        )

    column_types = {
        column["name"]: column["type"]
        for column in (fact_table.columns or [])
        if isinstance(column, dict)
        and isinstance(column.get("name"), str)
        and isinstance(column.get("type"), str)
    }
    column_names = set(column_types)
    for column in (measure_column, distinct_column):
        if column is not None and column not in column_names:
            raise HTTPException(
                status_code=422,
                detail=f"{role}: column {column!r} is not a column of the referenced fact table",
            )
    for condition in conditions:
        if condition.column not in column_names:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"{role}: condition column {condition.column!r} is not a column of the "
                    "referenced fact table"
                ),
            )
        _validate_fact_condition_type(
            condition,
            column_type=column_types[condition.column],
            role=role,
        )

    if row_filters:
        filter_names = {
            row["name"]
            for row in (fact_table.row_filters or [])
            if isinstance(row, dict) and "name" in row
        }
        for name in row_filters:
            if name not in filter_names:
                raise HTTPException(
                    status_code=422,
                    detail=f"{role}: row filter {name!r} is not defined on the referenced "
                    "fact table",
                )


def _condition_values(condition: FactCondition) -> list[object]:
    """Return the scalar values the worker will compile for one condition.

    ``IN`` and ``NOT IN`` accept either a JSON list or a comma-separated string,
    so validate the exact values the collector will compile.
    """
    value = condition.value
    if condition.operator not in {"in", "not_in"}:
        return [] if value is None else [value]
    if isinstance(value, list):
        return list(value)
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return [] if value is None else [value]


def _is_numeric_condition_value(value: object) -> bool:
    """Match the collector's unquoted numeric-literal contract.

    Native numbers and legacy numeric strings are accepted. Booleans and
    boolean-looking strings are rejected even though all are scalar JSON values:
    a numeric predicate must never silently become ``amount > TRUE``.
    """
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return False
    try:
        literal = quote_sql_literal(value, SqlDialect.clickhouse)
    except ValueError:
        return False
    return not literal.startswith("'") and literal not in {"TRUE", "FALSE"}


def _is_boolean_condition_value(value: object) -> bool:
    if isinstance(value, bool):
        return True
    return isinstance(value, str) and value.strip().lower() in {"true", "false"}


def _validate_fact_condition_type(
    condition: FactCondition,
    *,
    column_type: str,
    role: str,
) -> None:
    """Reject condition operator/value mismatches against normalized column types.

    Operators are checked for ``number``, ``string``, ``bool`` and ``timestamp``
    columns. Values are checked only for ``number`` and ``bool``. Unknown legacy
    types accept any operator and scalar value.
    """
    normalized_type = column_type.strip().lower()
    operator = condition.operator
    column = condition.column

    if operator in _PATTERN_CONDITION_OPERATORS and normalized_type in {
        "number",
        "bool",
        "timestamp",
    }:
        raise HTTPException(
            status_code=422,
            detail=(
                f"{role}: operator {operator!r} is not compatible with "
                f"{normalized_type} column {column!r}"
            ),
        )
    if operator in {"is_true", "is_false"} and normalized_type in {
        "number",
        "string",
        "timestamp",
    }:
        raise HTTPException(
            status_code=422,
            detail=(
                f"{role}: operator {operator!r} is only compatible with boolean columns; "
                f"{column!r} is {normalized_type}"
            ),
        )
    if normalized_type == "bool" and operator not in _BOOLEAN_CONDITION_OPERATORS:
        raise HTTPException(
            status_code=422,
            detail=f"{role}: operator {operator!r} is not compatible with bool column {column!r}",
        )
    values = _condition_values(condition)
    if normalized_type == "number" and values:
        if not all(_is_numeric_condition_value(value) for value in values):
            suffix = "values" if operator in {"in", "not_in"} else "value"
            raise HTTPException(
                status_code=422,
                detail=f"{role}: numeric column {column!r} requires numeric {suffix}",
            )
    elif (
        normalized_type == "bool"
        and values
        and not all(_is_boolean_condition_value(value) for value in values)
    ):
        raise HTTPException(
            status_code=422,
            detail=f"{role}: boolean column {column!r} requires true or false",
        )


def _has_metric_breakdowns(
    *,
    breakdown_columns: list[str] | None,
    app_version_column: str | None,
    platform_column: str | None,
) -> bool:
    return bool(breakdown_columns or app_version_column or platform_column)


def _extract_create_breakdown_fields(
    data: FactMetricDefinition,
) -> tuple[list[str], str | None, str | None]:
    """Read shared metric breakdown fields when ``data`` is a create payload."""
    return (
        list(getattr(data, "breakdown_columns", []) or []),
        getattr(data, "app_version_column", None),
        getattr(data, "platform_column", None),
    )


def _reject_cross_table_ratio_breakdowns() -> None:
    raise HTTPException(
        status_code=422,
        detail=(
            "Ratio fact metric breakdowns require numerator and denominator "
            "to use the same fact table"
        ),
    )


async def _verify_fact_breakdown_columns(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    fact_table_id: uuid.UUID | None,
    breakdown_columns: list[str] | None,
    app_version_column: str | None,
    platform_column: str | None,
) -> None:
    """Validate fact breakdown dimensions against the fact table's stored columns.

    Rejects unknown ``breakdown_columns``, ``app_version_column``, or
    ``platform_column`` at save time so bad dimensions cannot fail collection.
    ``fact_table_id`` is the single or ratio-numerator table.
    """
    dimensions: list[tuple[str, str]] = [
        ("breakdown column", column) for column in (breakdown_columns or [])
    ]
    if app_version_column is not None:
        dimensions.append(("app_version_column", app_version_column))
    if platform_column is not None:
        dimensions.append(("platform_column", platform_column))
    if not dimensions or fact_table_id is None:
        return

    fact_table = await session.get(FactTable, fact_table_id)
    if fact_table is None or fact_table.project_id != project_id:
        raise HTTPException(
            status_code=422,
            detail="referenced fact table does not exist in the project",
        )
    column_names = {
        column["name"]
        for column in (fact_table.columns or [])
        if isinstance(column, dict) and isinstance(column.get("name"), str)
    }
    for label, column in dimensions:
        if column not in column_names:
            raise HTTPException(
                status_code=422,
                detail=f"{label} {column!r} is not a column of the referenced fact table",
            )


def _persisted_fact_table_id(metric: MetricDefinition) -> uuid.UUID | None:
    """The fact table a stored fact metric's breakdowns would group by.

    Single operand: the metric's own column. Ratio: the numerator's table out of
    ``config`` (the denominator must match it whenever breakdowns exist).
    """
    return next(
        (
            table_id
            for role, table_id, _operand in metric_operands(metric)
            if table_id is not None and role != "denominator"
        ),
        None,
    )


# The ``MetricDefinitionUpdate`` fields that change which columns a metric's
# breakdowns group by. A PATCH that sets none of them cannot introduce a bad
# dimension, so the persisted-dimension re-checks below are skipped for it — see
# ``update_metric_definition``.
_DIMENSION_UPDATE_FIELDS = frozenset({"breakdown_columns", "app_version_column", "platform_column"})


async def _verify_persisted_fact_breakdown_columns(
    session: AsyncSession, metric: MetricDefinition
) -> None:
    """Re-check breakdown dimensions on a dimension-only PATCH without ``definition``.

    Validates against the fact table's stored ``columns`` snapshot (which can
    lag live warehouse introspection), so callers run this only when the PATCH
    actually modified a dimension field.
    """
    kind = metric.kind if isinstance(metric.kind, MetricKind) else MetricKind(metric.kind)
    if kind is not MetricKind.fact:
        return
    await _verify_fact_breakdown_columns(
        session,
        metric.project_id,
        fact_table_id=_persisted_fact_table_id(metric),
        breakdown_columns=list(metric.breakdown_columns or []),
        app_version_column=metric.app_version_column,
        platform_column=metric.platform_column,
    )


def _verify_persisted_ratio_breakdown_compatibility(metric: MetricDefinition) -> None:
    """Guard an already-persisted metric when only dimension fields change.

    Called from the same gate as :func:`_verify_persisted_fact_breakdown_columns`
    and for the same reason: a PATCH that touches no dimension cannot make a
    ratio's breakdowns cross-table, so it is not asked to answer for one.
    """
    kind = metric.kind if isinstance(metric.kind, MetricKind) else MetricKind(metric.kind)
    if kind is not MetricKind.fact:
        return
    if metric.composition is None:
        return
    composition = (
        metric.composition
        if isinstance(metric.composition, MetricComposition)
        else MetricComposition(metric.composition)
    )
    if composition is not MetricComposition.ratio:
        return
    if not _has_metric_breakdowns(
        breakdown_columns=list(metric.breakdown_columns or []),
        app_version_column=metric.app_version_column,
        platform_column=metric.platform_column,
    ):
        return
    config = metric.config if isinstance(metric.config, Mapping) else {}
    numerator = config.get("numerator")
    denominator = config.get("denominator")
    if not isinstance(numerator, Mapping) or not isinstance(denominator, Mapping):
        return
    numerator_ft_id = numerator.get("fact_table_id")
    denominator_ft_id = denominator.get("fact_table_id")
    if numerator_ft_id is None or denominator_ft_id is None:
        return
    if str(numerator_ft_id) != str(denominator_ft_id):
        _reject_cross_table_ratio_breakdowns()


async def _verify_fact_metric(
    session: AsyncSession,
    project_id: uuid.UUID,
    data: FactMetricDefinition,
    *,
    breakdown_columns: list[str] | None = None,
    app_version_column: str | None = None,
    platform_column: str | None = None,
) -> None:
    """Validate a fact metric's operand(s) and dimensions against their fact table(s).

    Operand columns are checked per operand; the breakdown dimensions are checked
    once, against the table the collector will actually group by — see
    :func:`_verify_fact_breakdown_columns`.
    """
    if breakdown_columns is None and app_version_column is None and platform_column is None:
        breakdown_columns, app_version_column, platform_column = _extract_create_breakdown_fields(
            data
        )
    if data.numerator is not None and data.denominator is not None:
        if (
            _has_metric_breakdowns(
                breakdown_columns=breakdown_columns,
                app_version_column=app_version_column,
                platform_column=platform_column,
            )
            and data.numerator.fact_table_id != data.denominator.fact_table_id
        ):
            _reject_cross_table_ratio_breakdowns()
        operands: list[tuple[str, FactOperand]] = [
            ("numerator", data.numerator),
            ("denominator", data.denominator),
        ]
        for role, operand in operands:
            await _verify_fact_operand(
                session,
                project_id,
                fact_table_id=operand.fact_table_id,
                measure_column=operand.measure_column,
                distinct_column=operand.distinct_column,
                row_filters=operand.row_filters,
                conditions=operand.conditions,
                role=role,
            )
        await _verify_fact_breakdown_columns(
            session,
            project_id,
            fact_table_id=data.numerator.fact_table_id,
            breakdown_columns=breakdown_columns,
            app_version_column=app_version_column,
            platform_column=platform_column,
        )
        return

    # SINGLE: the schema guarantees fact_table_id is set for a single fact metric.
    if data.fact_table_id is None:
        raise ValueError("single fact metric requires fact_table_id")
    await _verify_fact_operand(
        session,
        project_id,
        fact_table_id=data.fact_table_id,
        measure_column=data.measure_column,
        distinct_column=data.distinct_column,
        row_filters=data.row_filters,
        conditions=data.conditions,
        role="single",
    )
    await _verify_fact_breakdown_columns(
        session,
        project_id,
        fact_table_id=data.fact_table_id,
        breakdown_columns=breakdown_columns,
        app_version_column=app_version_column,
        platform_column=platform_column,
    )


def _metric_search_clause(search: str | None) -> ColumnElement[bool] | None:
    """Shared free-text filter for ``list_metric_definitions`` and active KPI counts.

    Matches stripped ``search`` across ``name``, ``display_name``, and
    ``description`` so the table and the KPI strip search the same fields.
    Returns ``None`` for blank terms.
    """
    term = (search or "").strip()
    if not term:
        return None
    return or_(
        MetricDefinition.name.icontains(term, autoescape=True),
        MetricDefinition.display_name.icontains(term, autoescape=True),
        MetricDefinition.description.icontains(term, autoescape=True),
    )


async def count_active_metric_definitions(
    session: AsyncSession,
    slug: str,
    *,
    kind: MetricKind | None = None,
    search: str | None = None,
) -> int:
    """Count active metrics across the project for the catalog KPI strip.

    Applies the list's ``kind`` and ``search`` filters. Takes no ``status`` filter
    because filtering the list by status must not change the number of active metrics.
    The list's ``reviewed``, owner and fact-table filters are not applied here.
    """
    project_id = await resolve_project_id(session, slug)
    query = select(func.count(MetricDefinition.id)).where(
        MetricDefinition.project_id == project_id,
        MetricDefinition.status == MetricStatus.active,
    )
    if kind:
        query = query.where(MetricDefinition.kind == kind)
    search_clause = _metric_search_clause(search)
    if search_clause is not None:
        query = query.where(search_clause)
    return int((await session.execute(query)).scalar() or 0)


async def _fact_table_reader_ids(
    session: AsyncSession, project_id: uuid.UUID, fact_table_id: uuid.UUID
) -> list[uuid.UUID]:
    """Ids of this project's fact metrics that read ``fact_table_id``, either operand.

    One query for the project's fact metrics and the membership test in Python,
    bounded by the project's metric count — the same trade
    ``fact_table_service.list_fact_table_items`` makes for ``metric_count``.
    """
    fact_metrics = (
        (
            await session.execute(
                select(MetricDefinition).where(
                    MetricDefinition.project_id == project_id,
                    MetricDefinition.kind == MetricKind.fact,
                )
            )
        )
        .scalars()
        .all()
    )
    return [metric.id for metric in fact_metrics if fact_table_id in metric_fact_table_ids(metric)]


async def list_metric_definitions(
    session: AsyncSession,
    slug: str,
    *,
    status: list[MetricStatus] | None = None,
    kind: MetricKind | None = None,
    search: str | None = None,
    reviewed: bool | None = None,
    owner_id: uuid.UUID | None = None,
    fact_table_id: uuid.UUID | None = None,
    offset: int = 0,
    limit: int = 200,
) -> tuple[list[MetricDefinition], int]:
    project_id = await resolve_project_id(session, slug)
    query = select(MetricDefinition).where(MetricDefinition.project_id == project_id)
    count_query = select(func.count(MetricDefinition.id)).where(
        MetricDefinition.project_id == project_id
    )

    if status:
        query = query.where(MetricDefinition.status.in_(status))
        count_query = count_query.where(MetricDefinition.status.in_(status))
    if kind:
        query = query.where(MetricDefinition.kind == kind)
        count_query = count_query.where(MetricDefinition.kind == kind)
    search_clause = _metric_search_clause(search)
    if search_clause is not None:
        query = query.where(search_clause)
        count_query = count_query.where(search_clause)
    # Review status and owner narrow the list the same way status/kind do, so a
    # "Needs review" chip pages server-side instead of filtering a loaded slice.
    # ``None`` means "any", never "unowned"/"unreviewed".
    if reviewed is not None:
        query = query.where(MetricDefinition.reviewed.is_(reviewed))
        count_query = count_query.where(MetricDefinition.reviewed.is_(reviewed))
    if owner_id is not None:
        query = query.where(MetricDefinition.owner_id == owner_id)
        count_query = count_query.where(MetricDefinition.owner_id == owner_id)
    # Filter via ``metric_fact_table_ids`` so cross-table ratio denominators
    # stored in ``config`` JSON match the fact-table list's ``metric_count``.
    if fact_table_id is not None:
        reader_ids = await _fact_table_reader_ids(session, project_id, fact_table_id)
        query = query.where(MetricDefinition.id.in_(reader_ids))
        count_query = count_query.where(MetricDefinition.id.in_(reader_ids))

    total = (await session.execute(count_query)).scalar() or 0
    result = await session.execute(
        query.order_by(
            MetricDefinition.order.asc(),
            MetricDefinition.created_at.desc(),
            MetricDefinition.id.asc(),
        )
        .offset(offset)
        .limit(min(limit, _LIST_HARD_CAP))
    )
    return list(result.scalars().all()), int(total)


@dataclass(frozen=True)
class _MetricListEnrichment:
    latest_value: float | None
    latest_bucket: datetime | None
    spark: list[float]
    latest_signal: MetricSignalResponse | None


async def _load_latest_values(
    session: AsyncSession,
    grids: Mapping[uuid.UUID, MetricGrid],
) -> dict[uuid.UUID, tuple[datetime, float, list[float]]]:
    """Load latest value, latest bucket, and trailing sparkline in one query.

    Sums per bucket over each metric's :func:`tripl.metric_grid.grid_population_filter`
    and uses ``row_number()`` to cap rows at ``len(grids) * _SPARK_POINTS``.
    """
    if not grids:
        return {}
    # Metrics on the same grid share one predicate.
    populations: dict[tuple[bool, str | None], list[MetricGrid]] = {}
    for grid in grids.values():
        own_rows = grid.scan_config_id is None
        key = (own_rows, None if own_rows else grid.interval)
        populations.setdefault(key, []).append(grid)
    totals = (
        select(
            MetricValue.metric_definition_id.label("metric_definition_id"),
            MetricValue.bucket.label("bucket"),
            func.sum(MetricValue.value).label("value"),
        )
        .where(
            or_(
                *(
                    and_(
                        MetricValue.metric_definition_id.in_(
                            [grid.metric_definition_id for grid in members]
                        ),
                        grid_population_filter(
                            MetricValue.scan_config_id,
                            interval=members[0].interval,
                            scan_config_id=members[0].scan_config_id,
                        ),
                    )
                    for members in populations.values()
                )
            )
        )
        .group_by(MetricValue.metric_definition_id, MetricValue.bucket)
        .subquery()
    )
    ranked = select(
        totals,
        func.row_number()
        .over(partition_by=totals.c.metric_definition_id, order_by=totals.c.bucket.desc())
        .label("rn"),
    ).subquery()
    rows = (
        await session.execute(
            select(ranked.c.metric_definition_id, ranked.c.bucket, ranked.c.value)
            .where(ranked.c.rn <= _SPARK_POINTS)
            .order_by(ranked.c.metric_definition_id, ranked.c.bucket)
        )
    ).all()
    series_by_id: dict[uuid.UUID, list[tuple[datetime, float]]] = {}
    for metric_id, bucket, value in rows:
        series_by_id.setdefault(metric_id, []).append((bucket, float(value)))
    result: dict[uuid.UUID, tuple[datetime, float, list[float]]] = {}
    for metric_id, series in series_by_id.items():
        latest_bucket, latest_value = series[-1]
        spark = [value for _bucket, value in series]
        result[metric_id] = (latest_bucket, latest_value, spark)
    return result


async def _build_list_enrichment(
    session: AsyncSession,
    metrics: list[MetricDefinition],
    *,
    recent_window: timedelta | None = None,
) -> dict[uuid.UUID, _MetricListEnrichment]:
    """Build latest value, sparkline, and open signal for one page in three queries.

    Takes ORM rows so ``is_metric_monitored`` checks ``status`` and
    ``anomaly_detection_enabled`` without extra queries.
    """
    metric_ids = [metric.id for metric in metrics]
    # Each metric is read and scored on its OWN grid. Resolved HERE rather than
    # taken from ``MetricDefinition.interval``, which is NULL for an
    # ``event_composition`` metric whose grid comes from its source scan.
    grids = (
        metric_grids(
            (await session.execute(metric_grid_stmt(MetricDefinition.id.in_(metric_ids)))).all()
        )
        if metric_ids
        else {}
    )
    latest_values = await _load_latest_values(session, grids)
    # Gate open signals on ``is_metric_monitored`` (active + detection enabled)
    # so archived or disabled metrics with historical anomalies report none.
    latest_anomalies = await latest_metric_anomalies(
        session,
        [metric.id for metric in metrics if is_metric_monitored(metric)],
    )
    enrichment: dict[uuid.UUID, _MetricListEnrichment] = {}
    for metric_id in metric_ids:
        value_row = latest_values.get(metric_id)
        latest_bucket = value_row[0] if value_row else None
        latest_value = value_row[1] if value_row else None
        spark = value_row[2] if value_row else []
        signal: MetricSignalResponse | None = None
        anomaly = latest_anomalies.get(metric_id)
        grid = grids.get(metric_id)
        if anomaly is not None:
            state = classify_signal_state(
                anomaly_bucket=anomaly.bucket,
                latest_metric_bucket=latest_bucket,
                interval=scan_interval_to_timedelta(grid.interval if grid is not None else None),
                recent_window=recent_window,
            )
            if state is not None:
                signal = _signal_from_anomaly(anomaly, state=state)
        enrichment[metric_id] = _MetricListEnrichment(
            latest_value=latest_value,
            latest_bucket=latest_bucket,
            spark=spark,
            latest_signal=signal,
        )
    return enrichment


async def list_metric_definitions_enriched(
    session: AsyncSession,
    slug: str,
    *,
    status: list[MetricStatus] | None = None,
    kind: MetricKind | None = None,
    search: str | None = None,
    reviewed: bool | None = None,
    owner_id: uuid.UUID | None = None,
    fact_table_id: uuid.UUID | None = None,
    offset: int = 0,
    limit: int = 200,
) -> tuple[list[MetricDefinitionListItem], int]:
    """List rows enriched with per-metric latest value + latest signal + spark.

    Enrichment is three BATCHED queries across all listed ids (one per concern:
    values, anomalies, grids), never one-per-metric.
    """
    metrics, total = await list_metric_definitions(
        session,
        slug,
        status=status,
        kind=kind,
        search=search,
        reviewed=reviewed,
        owner_id=owner_id,
        fact_table_id=fact_table_id,
        offset=offset,
        limit=limit,
    )
    # The project's open-signal window is read once per request off any listed row
    # (all listed metrics belong to ``slug``'s project); an empty page classifies
    # nothing, so the lookup is skipped entirely.
    recent_window = (
        await _get_project_recent_signal_window(session, metrics[0].project_id) if metrics else None
    )
    enrichment = await _build_list_enrichment(
        session,
        metrics,
        recent_window=recent_window,
    )
    items: list[MetricDefinitionListItem] = []
    for metric in metrics:
        item = MetricDefinitionListItem.model_validate(metric)
        extra = enrichment.get(metric.id)
        if extra is not None:
            item = item.model_copy(
                update={
                    "latest_value": extra.latest_value,
                    "latest_bucket": extra.latest_bucket,
                    "latest_signal": extra.latest_signal,
                    "spark": extra.spark,
                }
            )
        items.append(item)
    return items, total


async def get_metric_definition(
    session: AsyncSession, slug: str, metric_id: uuid.UUID
) -> MetricDefinition:
    project_id = await resolve_project_id(session, slug)
    result = await session.execute(
        select(MetricDefinition).where(
            MetricDefinition.id == metric_id,
            MetricDefinition.project_id == project_id,
        )
    )
    metric = result.scalar_one_or_none()
    if metric is None:
        raise HTTPException(status_code=404, detail="Metric definition not found")
    return metric


def _collection_schedule(
    metric: MetricDefinition,
    latest_bucket: datetime | None,
    *,
    now: datetime,
    settling_delay: timedelta | None,
) -> tuple[datetime | None, bool]:
    """Return ``(next_collection_at, collection_due)`` using scheduler semantics.

    Applies to active ``fact``/``sql`` metrics with an interval. Checks error
    cooldown first, then compares ``collection_progress_to`` against the bucket
    boundary and, for monitored metrics with ``last_collected_at``, the settling
    instant (scheduler polls every 5 minutes). ``settling_delay`` is ``None`` for a
    project that does not score its metrics.
    """
    status = (
        metric.status if isinstance(metric.status, MetricStatus) else MetricStatus(metric.status)
    )
    kind = metric.kind if isinstance(metric.kind, MetricKind) else MetricKind(metric.kind)
    if status is not MetricStatus.active or kind not in (MetricKind.fact, MetricKind.sql):
        return None, False
    if metric.interval is None:
        return None, False

    interval_code = str(metric.interval)
    delta = get_interval(interval_code).delta
    moment = to_utc(now)

    # The scheduler's own rule: answering from the watermark alone would say "due
    # now" for a metric the dispatcher skips until its error cooldown expires.
    cooldown_until = metric_definition_cooldown_until(metric, now=moment)
    if cooldown_until is not None:
        return cooldown_until, False

    current_boundary = floor_to_bucket(moment, interval_code)
    progress_to = collection_progress_to(
        last_bucket=latest_bucket,
        watermark=metric.last_collection_window_to,
        delta=delta,
    )
    if progress_to is None or progress_to < current_boundary:
        return moment, True
    next_at = current_boundary + delta
    if (
        settling_delay is not None
        and is_metric_monitored(metric)
        and metric.last_collected_at is not None
    ):
        settled_at = latest_settled_at(moment, interval_code, settling_delay)
        if to_utc(metric.last_collected_at) < settled_at:
            return moment, True
        next_at = min(next_at, settled_at + delta)
    return next_at, False


async def get_metric_definition_enriched(
    session: AsyncSession, slug: str, metric_id: uuid.UUID
) -> MetricDefinitionDetailResponse:
    """Return a metric detail row with exact next-scheduler metadata."""
    metric = await get_metric_definition(session, slug, metric_id)
    latest_bucket = await session.scalar(
        select(func.max(MetricValue.bucket)).where(
            MetricValue.metric_definition_id == metric.id,
            MetricValue.scan_config_id.is_(None),
        )
    )
    settling_delays = await session.run_sync(load_metric_settling_delays, [metric.project_id])
    next_collection_at, collection_due = _collection_schedule(
        metric,
        latest_bucket,
        now=datetime.now(UTC),
        settling_delay=settling_delays.get(metric.project_id),
    )
    return MetricDefinitionDetailResponse.model_validate(metric).model_copy(
        update={
            "next_collection_at": next_collection_at,
            "collection_due": collection_due,
        }
    )


def _dialect_lint_targets(values: Mapping[str, object]) -> list[tuple[str | None, str, str, str]]:
    """Extract ``(role, source_kind, source_id, sql)`` dialect-lint targets.

    Includes ``sql`` metric queries and ``fact`` operand ``filter_sql`` strings.
    Keying by source ensures moving unchanged SQL to another dialect is linted.
    """
    normalised = _normalise_definition_value(dict(values))
    if not isinstance(normalised, dict):
        return []
    config = normalised.get("config")
    config = config if isinstance(config, dict) else {}
    kind = normalised.get("kind")
    targets: list[tuple[str | None, str, str, str]] = []
    if kind == MetricKind.sql.value:
        metric_sql = config.get("metric_sql")
        data_source_id = normalised.get("data_source_id")
        if isinstance(metric_sql, str) and data_source_id is not None:
            targets.append((None, "data_source", str(data_source_id), metric_sql))
    elif kind == MetricKind.fact.value:
        operands: list[tuple[str | None, object]]
        if normalised.get("composition") == MetricComposition.ratio.value:
            operands = [(role, config.get(role)) for role in ("numerator", "denominator")]
        else:
            operands = [(None, {**config, "fact_table_id": normalised.get("fact_table_id")})]
        for role, operand in operands:
            if not isinstance(operand, dict):
                continue
            filter_sql = operand.get("filter_sql")
            fact_table_id = operand.get("fact_table_id")
            if isinstance(filter_sql, str) and fact_table_id is not None:
                targets.append((role, "fact_table", str(fact_table_id), filter_sql))
    return targets


async def _lint_target_dialect(
    session: AsyncSession, source_kind: str, source_id: str
) -> SqlDialect | None:
    """The dialect a lint target's SQL runs on, or ``None`` when it cannot be told."""
    try:
        data_source_id: uuid.UUID | None = uuid.UUID(source_id)
    except ValueError:
        return None
    if source_kind == "fact_table":
        fact_table = await session.get(FactTable, data_source_id)
        data_source_id = fact_table.data_source_id if fact_table is not None else None
    if data_source_id is None:
        return None
    data_source = await session.get(DataSource, data_source_id)
    if data_source is None:
        return None
    try:
        return dialect_for_db_type(str(data_source.db_type))
    except ValueError:
        return None


async def _reject_dialect_mismatches(
    session: AsyncSession,
    values: Mapping[str, object],
    *,
    previous: Mapping[str, object] | None = None,
) -> None:
    """Raise 422 if new or changed SQL fails ``lint_dialect_sql`` for its dialect.

    Skips targets unchanged from ``previous`` so legacy metrics stay editable. Call it
    after the existence checks: ``_lint_target_dialect`` loads by id with no project
    filter, so only those checks keep another project's source out.
    """
    already_stored = set(_dialect_lint_targets(previous)) if previous is not None else set()
    for target in _dialect_lint_targets(values):
        if target in already_stored:
            continue
        role, source_kind, source_id, sql = target
        dialect = await _lint_target_dialect(session, source_kind, source_id)
        if dialect is None:
            continue
        mismatch = lint_dialect_sql(sql, dialect)
        if mismatch is not None:
            raise HTTPException(
                status_code=422, detail=mismatch if role is None else f"{role}: {mismatch}"
            )


async def _next_metric_order(session: AsyncSession, project_id: uuid.UUID) -> int:
    """Return one past the project's highest ``order``, the append position.

    If new metrics all got order 0, the newest-first tie-break would list them
    above older metrics with the same order.
    """
    highest = await session.scalar(
        select(func.max(MetricDefinition.order)).where(MetricDefinition.project_id == project_id)
    )
    return 0 if highest is None else int(highest) + 1


async def create_metric_definition(
    session: AsyncSession, slug: str, data: MetricDefinitionCreate
) -> MetricDefinition:
    project_id = await resolve_project_id(session, slug)

    existing = await session.scalar(
        select(MetricDefinition.id).where(
            MetricDefinition.project_id == project_id,
            MetricDefinition.name == data.name,
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=409, detail="Metric definition with this name already exists in project"
        )

    # Kind-specific existence checks that the schema cannot do (need the DB).
    if isinstance(data, SqlMetricCreate):
        await load_project_data_source(session, project_id, data.data_source_id)
    elif isinstance(data, FactMetricCreate):
        await _verify_fact_metric(session, project_id, data)
    elif isinstance(data, EventCompositionMetricCreate):
        await _verify_composition_refs(session, project_id, data)
    await _reject_dialect_mismatches(session, data.to_definition_values())

    await require_project_member_owners(session, project_id, [data.owner_id])

    create_values = data.to_create_values()
    if not create_values.get("order"):
        # Older clients send 0 when no position was picked, so 0 means append, like None.
        create_values["order"] = await _next_metric_order(session, project_id)

    metric = MetricDefinition(project_id=project_id, **create_values)
    session.add(metric)
    await session.flush()
    await subscription_service.move_owner(
        session,
        project_id=project_id,
        entity_type=subscription_service.METRIC,
        previous_owners={metric.id: None},
        owner_id=metric.owner_id,
    )
    await session.commit()
    await session.refresh(metric)
    await reindex_main_branch(session, project_id, slug=slug)
    return metric


async def _delete_metric_scope_anomalies(session: AsyncSession, metric_id: uuid.UUID) -> None:
    """Delete ``MetricAnomaly`` rows for ``metric_id`` (``scope_type='metric'``).

    ``MetricAnomaly`` has no FK to ``MetricDefinition``, so callers dropping a
    metric or its history must delete these rows explicitly.
    """
    await session.execute(
        sql_delete(MetricAnomaly).where(
            MetricAnomaly.scope_type == MetricScopeType.metric.value,
            MetricAnomaly.scope_ref == str(metric_id),
        )
    )


async def _clear_collected_metric_data(session: AsyncSession, metric: MetricDefinition) -> None:
    """Delete collected values, breakdowns, and anomalies, and reset collection state.

    A kept ``last_collection_window_to`` would stop the next run from backfilling the new
    series. The caller holds the dispatcher lock and has checked that no collection runs.
    A worker alive past ``STALE_ACTIVE_SCAN_JOB_TIMEOUT`` can still race this delete.
    """
    metric_id = metric.id
    await session.execute(
        sql_delete(MetricValue).where(MetricValue.metric_definition_id == metric_id)
    )
    await session.execute(
        sql_delete(MetricValueBreakdown).where(
            MetricValueBreakdown.metric_definition_id == metric_id
        )
    )
    await _delete_metric_scope_anomalies(session, metric_id)
    metric.last_collected_at = None
    metric.last_collection_window_to = None
    metric.last_collection_status = None
    metric.last_collection_error = None
    # Cleared with the status it belongs to: a reset that left the failure
    # timestamp behind would leave the metric cooling down from a failure the
    # reset just erased.
    metric.last_collection_failed_at = None
    metric.scoring_pending_since = None


def _normalise_definition_value(value: object) -> object:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {key: _normalise_definition_value(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [_normalise_definition_value(item) for item in value]
    return value


async def _reject_definition_change_during_collection(session: AsyncSession) -> None:
    """Roll back pending edits and raise 409 for a definition change during collection.

    The running worker keeps writing buckets of the old definition, and its watermark
    stops later scheduled runs from recomputing them. Clearing the series would also
    erase the ``running`` marker, so the scheduler could start a second run beside it.
    """
    # Nothing has been committed yet: roll back so the rejected request cannot
    # leave a half-applied presentation edit pending in the session.
    await session.rollback()
    raise HTTPException(
        status_code=409,
        detail="Metric collection is already running; retry the change when it finishes",
    )


def _persisted_definition_columns(metric: MetricDefinition) -> dict[str, object]:
    """The definition columns exactly as they sit in the row, raw ``config`` and all."""
    return {
        "kind": metric.kind,
        "aggregation": metric.aggregation,
        "composition": metric.composition,
        "config": metric.config or {},
        "fact_table_id": metric.fact_table_id,
        "data_source_id": metric.data_source_id,
        "interval": metric.interval,
        "replay_chunk_interval": metric.replay_chunk_interval,
        "numerator_event_id": metric.numerator_event_id,
        "numerator_event_type_id": metric.numerator_event_type_id,
        "denominator_event_id": metric.denominator_event_id,
        "denominator_event_type_id": metric.denominator_event_type_id,
    }


def _stored_definition_values(metric: MetricDefinition) -> dict[str, object] | None:
    """Re-parse the row's persisted definition through its Pydantic model.

    Produces the same normalized shape as incoming definitions for semantic
    comparison; returns ``None`` if unparseable so callers fall back to raw columns.
    """
    kind = metric.kind if isinstance(metric.kind, MetricKind) else MetricKind(metric.kind)
    config = dict(metric.config) if isinstance(metric.config, Mapping) else {}
    model: (
        type[FactMetricDefinition]
        | type[SqlMetricDefinition]
        | type[EventCompositionMetricDefinition]
    )
    payload: dict[str, object] = {"kind": kind}
    if kind is MetricKind.fact:
        model = FactMetricDefinition
        payload["interval"] = metric.interval
        payload["replay_chunk_interval"] = metric.replay_chunk_interval
        raw_composition = metric.composition or MetricComposition.single
        composition = (
            raw_composition
            if isinstance(raw_composition, MetricComposition)
            else MetricComposition(raw_composition)
        )
        payload["composition"] = composition
        if composition is MetricComposition.ratio:
            # A ratio keeps both operands in ``config`` and MUST leave the
            # single-operand columns unset, so they are not fed back in (the
            # schema rejects a ratio that carries them).
            payload["numerator"] = config.get("numerator")
            payload["denominator"] = config.get("denominator")
        else:
            payload["fact_table_id"] = metric.fact_table_id
            payload["aggregation"] = metric.aggregation
            payload["measure_column"] = config.get("measure_column")
            payload["distinct_column"] = config.get("distinct_column")
            payload["row_filters"] = config.get("row_filters") or []
            payload["filter_sql"] = config.get("filter_sql")
            payload["conditions"] = config.get("conditions") or []
    elif kind is MetricKind.sql:
        model = SqlMetricDefinition
        payload["interval"] = metric.interval
        payload["replay_chunk_interval"] = metric.replay_chunk_interval
        payload["config"] = config
        payload["data_source_id"] = metric.data_source_id
    else:
        # ``event_composition`` has no data source and no interval of its own.
        model = EventCompositionMetricDefinition
        payload["composition"] = metric.composition
        payload["numerator_event_id"] = metric.numerator_event_id
        payload["numerator_event_type_id"] = metric.numerator_event_type_id
        payload["denominator_event_id"] = metric.denominator_event_id
        payload["denominator_event_type_id"] = metric.denominator_event_type_id
        payload["user_id_column"] = config.get("user_id_column")

    try:
        definition = model.model_validate(payload)
    except ValidationError, ValueError, TypeError:
        return None
    return definition.to_definition_values()


def _definition_values_changed(metric: MetricDefinition, new_values: dict[str, object]) -> bool:
    """Return whether ``new_values`` differs semantically from the stored definition.

    Compares ``to_definition_values()`` output so newly defaulted schema keys do
    not wipe legacy history on presentation edits. Falls back conservatively to
    raw columns if the stored definition cannot be parsed.
    """
    current_values = _stored_definition_values(metric) or _persisted_definition_columns(metric)
    return _normalise_definition_value(current_values) != _normalise_definition_value(new_values)


async def _apply_definition_update(
    session: AsyncSession,
    metric: MetricDefinition,
    definition: MetricDefinitionConfigUpdate,
    *,
    collection_running: bool,
) -> None:
    """Validate and apply a ``definition`` update, clearing data if it changed.

    Runs the same DB existence and dialect checks as creation. Raises 409 if
    the definition changed materially while ``collection_running`` is true.
    """
    project_id = metric.project_id
    if isinstance(definition, SqlMetricDefinition):
        await load_project_data_source(session, project_id, definition.data_source_id)
    elif isinstance(definition, FactMetricDefinition):
        await _verify_fact_metric(
            session,
            project_id,
            definition,
            breakdown_columns=list(metric.breakdown_columns or []),
            app_version_column=metric.app_version_column,
            platform_column=metric.platform_column,
        )
    elif isinstance(definition, EventCompositionMetricDefinition):
        await _verify_composition_refs(session, project_id, definition)

    new_values = definition.to_definition_values()
    stored_values = _stored_definition_values(metric) or _persisted_definition_columns(metric)
    await _reject_dialect_mismatches(session, new_values, previous=stored_values)
    changed = _definition_values_changed(metric, new_values)
    if changed and collection_running:
        # Before the first write: a rejected change must leave the row alone.
        await _reject_definition_change_during_collection(session)
    for key, value in new_values.items():
        setattr(metric, key, value)
    if changed:
        await _clear_collected_metric_data(session, metric)


async def _has_alert_pass(session: AsyncSession, metric: MetricDefinition) -> bool:
    """Whether some later worker pass still evaluates, and so can close, this metric's alerts.

    Fact and SQL metrics are dispatched by their own collection, compositions by scan runs.
    """
    if not is_metric_monitored(metric):
        return False
    return metric.kind != MetricKind.event_composition or await project_has_scheduled_scan(
        session, metric.project_id
    )


async def update_metric_definition(
    session: AsyncSession,
    slug: str,
    metric_id: uuid.UUID,
    data: MetricDefinitionUpdate,
) -> MetricDefinition:
    # MUST precede every ORM read in this transaction. Same advisory-lock key as
    # ``trigger_metric_collection`` and the scheduler: otherwise a tick can stamp
    # ``running`` between our read and the commit, and clearing the series would
    # wipe that marker and race a worker writing old-definition buckets. The commit
    # below releases the lock. A presentation-only PATCH takes no lock.
    if data.definition is not None and not await _try_acquire_metric_dispatch_transaction_lock(
        session
    ):
        await session.rollback()
        raise HTTPException(status_code=409, detail="Metric collection dispatcher is busy")

    metric = await get_metric_definition(session, slug, metric_id)
    # Asked BEFORE anything is assigned below: an autoflush of those edits would
    # bump ``updated_at`` (``onupdate``), which is the timestamp the staleness
    # half of the guard reads — a crashed run's dead ``running`` marker would
    # then look freshly alive and block the very edit that replaces it.
    collection_running = metric_collection_in_progress(metric, now=datetime.now(UTC))
    # Presentation/lifecycle/dimension/monitoring fields: only the ones the client
    # explicitly sent. ``definition`` is applied separately below; ``name`` has no
    # update field and so can never be touched here.
    update_data = data.model_dump(exclude_unset=True, exclude={"definition"})
    previous_owner_id = metric.owner_id
    if "owner_id" in update_data and update_data["owner_id"] != previous_owner_id:
        await require_project_member_owners(session, metric.project_id, [update_data["owner_id"]])
    # The commit writes the metric row last. A scoring pass and a delete lock anomalies,
    # then rule states, then the row; an autoflush in between would take the row first
    # and deadlock with them on PostgreSQL.
    with session.no_autoflush:
        for key, value in update_data.items():
            setattr(metric, key, value)
        if data.definition is not None:
            await _apply_definition_update(
                session, metric, data.definition, collection_running=collection_running
            )
        elif update_data.keys() & _DIMENSION_UPDATE_FIELDS:
            # Re-check stored dimensions only when a dimension field changed so
            # legacy metrics with stale or empty fact-table column snapshots can
            # still be archived or renamed.
            _verify_persisted_ratio_breakdown_compatibility(metric)
            await _verify_persisted_fact_breakdown_columns(session, metric)
        if data.definition is not None or update_data.keys() & {
            "status",
            "anomaly_detection_enabled",
        }:
            if not await _has_alert_pass(session, metric):
                await close_metric_rule_states(
                    session, project_id=metric.project_id, metric_ids=[metric.id]
                )
            if not is_metric_monitored(metric):
                metric.scoring_pending_since = None
    if "owner_id" in update_data:
        await subscription_service.move_owner(
            session,
            project_id=metric.project_id,
            entity_type=subscription_service.METRIC,
            previous_owners={metric.id: previous_owner_id},
            owner_id=update_data["owner_id"],
        )
    await session.commit()
    await session.refresh(metric)
    await reindex_main_branch(session, metric.project_id, slug=slug)
    return metric


async def delete_metric_definition(session: AsyncSession, slug: str, metric_id: uuid.UUID) -> str:
    """Delete a metric definition, its anomalies, and alert-rule refs; return name.

    ``MetricValue`` and ``MetricValueBreakdown`` cascade via FK, while
    ``MetricAnomaly`` rows have no FK and are deleted explicitly here.
    """
    metric = await get_metric_definition(session, slug, metric_id)
    project_id = metric.project_id
    await lock_project_anomalies_for_request(session, project_id)
    await _delete_metric_scope_anomalies(session, metric_id)
    # Close before drop_deleted_metric_from_rule_filters, which clears states of
    # rules disabled by an emptied metric filter.
    await close_metric_rule_states(session, project_id=project_id, metric_ids=[metric_id])
    # Its id would otherwise outlive it in alert rules' ``metric`` filters, and
    # every later save of such a rule would 404 on the dangling id.
    await drop_deleted_metric_from_rule_filters(session, project_id=project_id, metric_id=metric_id)
    name = metric.name
    await session.delete(metric)
    await session.commit()
    await reindex_main_branch(session, project_id, slug=slug)
    return name


async def _dispatch_metric_collection(
    metric_id: uuid.UUID,
    kind: MetricKind,
    window: tuple[datetime, datetime] | None,
    *,
    fact_metric_ids: list[uuid.UUID] | None = None,
    organization_id: uuid.UUID | None = None,
) -> str | None:
    """Enqueue the per-kind collection task and return its job id (if any)."""
    window_from = window[0].isoformat() if window is not None else None
    window_to = window[1].isoformat() if window is not None else None
    if kind is MetricKind.fact:
        metric_ids = fact_metric_ids or [metric_id]
        enqueued = await enqueue_now(
            COLLECT_FACT_METRICS_BATCH,
            [str(item) for item in metric_ids],
            window_from,
            window_to,
            True,
            True,
            str(metric_id),
            organization_id=organization_id,
        )
    else:
        enqueued = await enqueue_now(
            COLLECT_METRIC_DEFINITIONS,
            str(metric_id),
            window_from,
            window_to,
            True,
            window is not None,
            organization_id=organization_id,
        )
    return enqueued.id


async def _fact_collection_group(
    session: AsyncSession,
    clicked: MetricDefinition,
) -> list[MetricDefinition]:
    """Return ``clicked`` plus the active fact metrics reachable through shared fact tables.

    A ratio metric can link two tables, so the group is transitive. Expansion is
    breadth-first and stops at ``MAX_MANUAL_COLLECT_GROUP``, which keeps the nearest
    metrics. Metrics left out keep their watermarks and are collected by the scheduler.
    """
    active = list(
        (
            await session.execute(
                select(MetricDefinition).where(
                    MetricDefinition.project_id == clicked.project_id,
                    MetricDefinition.kind == MetricKind.fact,
                    MetricDefinition.status == MetricStatus.active,
                )
            )
        )
        .scalars()
        .all()
    )
    metrics_by_table: dict[uuid.UUID, list[MetricDefinition]] = {}
    for candidate in active:
        for table_id in metric_fact_table_ids(candidate):
            metrics_by_table.setdefault(table_id, []).append(candidate)

    selected: dict[uuid.UUID, MetricDefinition] = {clicked.id: clicked}
    # Sorted throughout so an over-large graph truncates the same way every time.
    pending_tables = deque(sorted(metric_fact_table_ids(clicked), key=str))
    reached_tables = set(pending_tables)
    truncated = False
    while pending_tables and not truncated:
        table_id = pending_tables.popleft()
        candidates = sorted(
            metrics_by_table.get(table_id, []), key=lambda definition: str(definition.id)
        )
        for candidate in candidates:
            if candidate.id in selected:
                continue
            if len(selected) >= MAX_MANUAL_COLLECT_GROUP:
                truncated = True
                break
            selected[candidate.id] = candidate
            for next_table in sorted(metric_fact_table_ids(candidate), key=str):
                if next_table not in reached_tables:
                    reached_tables.add(next_table)
                    pending_tables.append(next_table)
    if truncated:
        logger.warning(
            "Manual collection of metric %s capped at %d metrics; the rest of its "
            "fact-table dependency graph stays on the scheduler",
            clicked.id,
            MAX_MANUAL_COLLECT_GROUP,
        )
    return sorted(selected.values(), key=lambda definition: str(definition.id))


async def effective_manual_window(
    session: AsyncSession,
    *,
    definitions: Sequence[MetricDefinition],
    interval_code: str,
) -> tuple[datetime, datetime]:
    """Compute the widened scan window for ``definitions`` on ``interval_code``.

    Async twin of ``_effective_value_window(manual_backfill=True)``: widens
    ``compute_manual_collect_window`` to each metric's resume point (two-bucket
    overlap or ``DEFAULT_COLLECTION_BUCKETS``). A scheduler tick before the worker runs can move it.
    """
    manual_from, manual_to = compute_manual_collect_window(interval_code)
    if not definitions:
        return manual_from, manual_to

    delta = get_interval(interval_code).delta
    time_to = floor_to_bucket(datetime.now(UTC), interval_code)
    # ONE grouped query for the whole group, not one per metric: a fact click can
    # sweep in up to MAX_MANUAL_COLLECT_GROUP metrics and this runs on a request
    # thread. ``scan_config_id.is_(None)`` is not optional — it is the filter
    # ``_resolve_value_window`` uses, and without it a catalog metric would resume
    # from an event-scope row that belongs to a different series.
    last_buckets: dict[uuid.UUID, datetime] = dict(
        (
            await session.execute(
                select(MetricValue.metric_definition_id, func.max(MetricValue.bucket))
                .where(
                    MetricValue.metric_definition_id.in_(
                        [definition.id for definition in definitions]
                    ),
                    MetricValue.scan_config_id.is_(None),
                )
                .group_by(MetricValue.metric_definition_id)
            )
        )
        .tuples()
        .all()
    )

    earliest = manual_from
    for definition in definitions:
        progress_to = collection_progress_to(
            last_bucket=last_buckets.get(definition.id),
            watermark=definition.last_collection_window_to,
            delta=delta,
        )
        if progress_to is not None:
            # The historical two-bucket overlap, copied from
            # ``_resolve_value_window``: the latest completed bucket and the one
            # before it are recomputed for late-arriving data. Dropping it here
            # would disclose a window two buckets narrower than the one that runs.
            resume_from = min(progress_to, time_to) - delta * 2
        else:
            resume_from = time_to - delta * DEFAULT_COLLECTION_BUCKETS
        earliest = min(earliest, resume_from)
    return earliest, manual_to


async def _reported_manual_window(
    session: AsyncSession,
    *,
    kind: MetricKind,
    clicked: MetricDefinition,
    collection_group: Sequence[MetricDefinition],
    dispatched: tuple[datetime, datetime],
) -> tuple[datetime, datetime]:
    """Compute the effective scan window reported by ``collect now``.

    Widens ``sql`` to its resume point and unions per-interval windows for
    ``fact`` (``_run_fact_metrics_batch`` recomputes per interval group and
    ignores dispatched bounds). Leaves dispatched args unchanged.
    """
    if kind is not MetricKind.fact:
        return await effective_manual_window(
            session, definitions=[clicked], interval_code=str(clicked.interval)
        )
    by_interval: dict[str, list[MetricDefinition]] = {}
    for definition in collection_group:
        if definition.interval is not None:
            by_interval.setdefault(str(definition.interval), []).append(definition)
    windows = [
        await effective_manual_window(session, definitions=group, interval_code=interval_code)
        for interval_code, group in sorted(by_interval.items())
    ]
    if not windows:
        # Unreachable through the handler: it 400s a fact/sql metric with no
        # interval before reaching here, and the clicked metric is always a member
        # of its own collection group. Spelled as a real fallback rather than an
        # ``assert`` so a future direct caller gets the dispatched window back
        # instead of a ``min()`` on an empty sequence.
        return dispatched
    return min(window[0] for window in windows), max(window[1] for window in windows)


async def _try_acquire_metric_dispatch_transaction_lock(session: AsyncSession) -> bool:
    """Acquire the Postgres transaction advisory lock shared with the scheduler.

    Uses ``METRIC_DEFINITION_DISPATCH_ADVISORY_LOCK_KEY`` and releases on
    commit or rollback. Returns ``True`` on SQLite (no advisory locks).
    """
    bind = session.get_bind()
    if bind.dialect.name != "postgresql":
        return True

    acquired = await session.scalar(
        text("SELECT pg_try_advisory_xact_lock(:key)"),
        {"key": METRIC_DEFINITION_DISPATCH_ADVISORY_LOCK_KEY},
    )
    return bool(acquired)


async def trigger_metric_collection(
    session: AsyncSession, slug: str, metric_id: uuid.UUID
) -> MetricCollectNowResponse:
    """Mark a metric ``running`` under the dispatcher lock, then enqueue its collection.

    A ``fact`` click marks its whole ``_fact_collection_group``. Committing the markers releases
    the lock, so only they stop a second dispatch during the enqueue. ``event_composition`` has
    no interval and resumes per source grid. Collection deletes its window, then upserts.
    """
    # This MUST precede every ORM read in the manual dispatch transaction. The
    # scheduler uses the same advisory-lock key, closing the read/check/write
    # race between a manual click and a scheduler tick.
    if not await _try_acquire_metric_dispatch_transaction_lock(session):
        await session.rollback()
        raise HTTPException(status_code=409, detail="Metric collection dispatcher is busy")
    metric = await get_metric_definition(session, slug, metric_id)
    kind = metric.kind if isinstance(metric.kind, MetricKind) else MetricKind(metric.kind)

    window: tuple[datetime, datetime] | None = None
    if kind in (MetricKind.fact, MetricKind.sql):
        if metric.interval is None:
            raise HTTPException(
                status_code=400,
                detail="Metric has no collection interval to backfill",
            )
        window = compute_manual_collect_window(metric.interval)

    collection_group = (
        await _fact_collection_group(session, metric) if kind is MetricKind.fact else [metric]
    )

    if any(
        metric_collection_in_progress(definition, now=datetime.now(UTC))
        for definition in collection_group
    ):
        # Release the transaction lock immediately; nothing has been changed.
        await session.rollback()
        raise HTTPException(status_code=409, detail="Metric collection is already running")

    # Read the resume points BEFORE the rows are stamped ``running`` below: the
    # stamp does not touch ``last_collection_window_to`` or any MetricValue, so
    # the answer is the same either way, but reading first keeps the disclosure
    # independent of the bookkeeping write.
    reported_window = (
        await _reported_manual_window(
            session,
            kind=kind,
            clicked=metric,
            collection_group=collection_group,
            dispatched=window,
        )
        if window is not None
        else None
    )

    # Mark the whole fact-table dependency group running before dispatch so the
    # scheduler cannot queue one of its active members independently while the
    # shared batch is waiting for a worker.
    for definition in collection_group:
        definition.last_collection_status = COLLECTION_STATUS_RUNNING
        definition.last_collection_error = None
    await session.commit()

    org_id = await session.scalar(
        select(Project.organization_id).where(Project.id == collection_group[0].project_id)
    )
    try:
        task_id = await _dispatch_metric_collection(
            metric_id,
            kind,
            window,
            fact_metric_ids=(
                [definition.id for definition in collection_group]
                if kind is MetricKind.fact
                else None
            ),
            organization_id=org_id,
        )
    except Exception as exc:  # enqueue failed, etc.
        for definition in collection_group:
            # Use ``mark_collection_error`` so ``last_collection_failed_at`` is
            # stamped for dispatcher backoff instead of reusing an older failure
            # or ``updated_at``.
            definition.mark_collection_error("Failed to dispatch collection task to worker")
        await session.commit()
        raise HTTPException(
            status_code=503,
            detail="Failed to dispatch collection task to worker",
        ) from exc

    return MetricCollectNowResponse(
        metric_id=metric_id,
        status="queued",
        # The window the worker will scan, which is the dispatched one WIDENED to
        # each swept-in metric's own resume point (see ``_reported_manual_window``).
        # It is not always equal to what was dispatched, and that asymmetry is the
        # point: the task is handed a floor, the user is shown the floor's effect.
        window_from=reported_window[0] if reported_window is not None else None,
        window_to=reported_window[1] if reported_window is not None else None,
        task_id=task_id,
        metric_count=len(collection_group),
    )


async def bulk_update_metric_definitions(
    session: AsyncSession,
    slug: str,
    data: MetricDefinitionBulkUpdate,
) -> None:
    project_id = await resolve_project_id(session, slug)
    metric_ids = set(data.metric_ids)
    if "owner_id" in data.model_fields_set:
        await require_project_member_owners(session, project_id, [data.owner_id])

    present = await session.scalar(
        select(func.count(MetricDefinition.id)).where(
            MetricDefinition.project_id == project_id,
            MetricDefinition.id.in_(metric_ids),
        )
    )
    if (present or 0) != len(metric_ids):
        raise HTTPException(status_code=404, detail="One or more metric definitions were not found")

    # ``exclude_unset`` keeps explicitly-provided fields only, so an explicit
    # ``owner_id: null`` is included and unassigns the owner; fields the client
    # never sent are left untouched.
    update_values = data.model_dump(exclude={"metric_ids"}, exclude_unset=True)
    previous_owners: dict[uuid.UUID, uuid.UUID | None] = {}
    if "owner_id" in update_values:
        owner_rows = await session.execute(
            select(MetricDefinition.id, MetricDefinition.owner_id).where(
                MetricDefinition.project_id == project_id,
                MetricDefinition.id.in_(metric_ids),
            )
        )
        previous_owners = {metric_id: owner_id for metric_id, owner_id in owner_rows}
    if (
        update_values.get("status", MetricStatus.active) != MetricStatus.active
        or update_values.get("anomaly_detection_enabled") is False
    ):
        await close_metric_rule_states(session, project_id=project_id, metric_ids=metric_ids)
        update_values["scoring_pending_since"] = None
    await session.execute(
        sql_update(MetricDefinition)
        .where(
            MetricDefinition.project_id == project_id,
            MetricDefinition.id.in_(metric_ids),
        )
        .values(**update_values)
    )
    if "owner_id" in update_values:
        await subscription_service.move_owner(
            session,
            project_id=project_id,
            entity_type=subscription_service.METRIC,
            previous_owners=previous_owners,
            owner_id=update_values["owner_id"],
        )
    await session.commit()
    await reindex_main_branch(session, project_id, slug=slug)


async def _write_catalog_order(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    requested: Sequence[MetricDefinition],
) -> None:
    """Write ``requested`` into their existing catalog slots and renumber ``0..n-1``.

    Uses ``(order, created_at desc, id)`` ordering so unlisted rows stay in
    place, breaks tied orders densely across the project, and updates only rows
    whose order changed to avoid bumping ``updated_at``.
    """
    result = await session.execute(
        select(MetricDefinition)
        .where(MetricDefinition.project_id == project_id)
        .order_by(
            MetricDefinition.order.asc(),
            MetricDefinition.created_at.desc(),
            MetricDefinition.id.asc(),
        )
    )
    catalog = list(result.scalars().all())
    requested_ids = {metric.id for metric in requested}
    slots = [index for index, metric in enumerate(catalog) if metric.id in requested_ids]
    # ``strict`` holds because both callers have already proved every requested id
    # belongs to this project and appears once.
    for slot, metric in zip(slots, requested, strict=True):
        catalog[slot] = metric
    for position, metric in enumerate(catalog):
        # Guarded so a reorder that settles the catalog into the numbering it
        # already had emits no UPDATE, and does not bump ``updated_at`` on rows
        # nobody moved.
        if metric.order != position:
            metric.order = position


async def reorder_metric_definitions(
    session: AsyncSession,
    slug: str,
    data: MetricDefinitionReorder,
) -> list[MetricDefinition]:
    project_id = await resolve_project_id(session, slug)
    result = await session.execute(
        select(MetricDefinition).where(
            MetricDefinition.project_id == project_id,
            MetricDefinition.id.in_(data.metric_ids),
        )
    )
    metrics = list(result.scalars().all())
    if len(set(data.metric_ids)) != len(data.metric_ids):
        # Checked before the ownership count, which a duplicated id passes
        # (both sides collapse to the same set) on the way to an IndexError 500.
        raise HTTPException(status_code=400, detail="Duplicate metric ids in the requested order")
    if len(metrics) != len(set(data.metric_ids)):
        raise HTTPException(
            status_code=400, detail="Some metric definitions do not belong to this project"
        )

    metrics_by_id = {metric.id: metric for metric in metrics}
    await _write_catalog_order(
        session,
        project_id=project_id,
        requested=[metrics_by_id[metric_id] for metric_id in data.metric_ids],
    )

    await session.commit()
    refreshed = await session.execute(
        select(MetricDefinition).where(
            MetricDefinition.project_id == project_id,
            MetricDefinition.id.in_(data.metric_ids),
        )
    )
    by_id = {metric.id: metric for metric in refreshed.scalars().all()}
    return [by_id[metric_id] for metric_id in data.metric_ids]


async def move_metric_definition(
    session: AsyncSession,
    slug: str,
    metric_id: uuid.UUID,
    data: MetricDefinitionMove,
) -> MetricDefinition:
    metric = await get_metric_definition(session, slug, metric_id)

    query = select(MetricDefinition).where(MetricDefinition.project_id == metric.project_id)
    if data.visible_metric_ids:
        query = query.where(MetricDefinition.id.in_(data.visible_metric_ids))

    result = await session.execute(
        query.order_by(
            MetricDefinition.order.asc(),
            MetricDefinition.created_at.desc(),
            MetricDefinition.id.asc(),
        )
    )
    ordered = list(result.scalars().all())
    ordered_ids = [item.id for item in ordered]
    if metric.id not in ordered_ids:
        raise HTTPException(status_code=400, detail="Metric is not present in the visible ordering")

    current_index = ordered_ids.index(metric.id)
    target_index = current_index - 1 if data.direction == "up" else current_index + 1
    if target_index < 0 or target_index >= len(ordered):
        return metric

    # Swap the two positions and renumber the catalog from the result. Swapping the
    # order values would do nothing for neighbours that share the same value.
    ordered[current_index], ordered[target_index] = (
        ordered[target_index],
        ordered[current_index],
    )
    await _write_catalog_order(session, project_id=metric.project_id, requested=ordered)
    await session.commit()
    await session.refresh(metric)
    return metric
