"""Worker tasks collecting per-bucket float values for catalog MetricDefinitions.

Supports ``fact`` (batched per fact table via ``collect_fact_metrics_batch``),
``sql`` (validated SELECT via ``adapter.get_preview_rows``), and
``event_composition`` (from ``event_metrics`` plus optional ``count_distinct``).

Idempotency: window-deletes affected ``(definition[, config])`` rows before
upserting (``fact``/``sql`` use ``scan_config_id = NULL``; ``event_composition``
uses the source ``scan_config_id``). Divide-by-zero (``None``) buckets are
omitted (``value`` is NOT NULL), leaving them absent. Tests monkey-patch
``_resolve_value_window`` as a global of this module.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import groupby
from typing import cast

from sqlalchemy import ColumnElement, and_, select, tuple_
from sqlalchemy import func as sa_func
from sqlalchemy import update as sa_update
from sqlalchemy.orm import Session

from tripl import cache
from tripl.core.adapters.base import AggregateSpec, BaseAdapter, rank_top_n_once
from tripl.core.adapters.measure_validator import (
    SqlDialect,
    dialect_for_db_type,
    validate_select_sql,
)
from tripl.core.bucketing import floor_to_bucket, to_utc
from tripl.core.bulk_rows import delete_window
from tripl.core.collection_progress import collection_progress_to
from tripl.core.errors import CollectionError
from tripl.core.intervals import IntervalSpec, get_interval
from tripl.core.metrics.coercion import (
    DEFAULT_USER_ID_COLUMN,
    SQL_VALUE_COLUMN,
    coerce_bucket,
    coerce_value,
)
from tripl.core.metrics.composition import evaluate_composition
from tripl.core.metrics.fact_aggregation import (
    SpecDedupKey,
    SpecRegistry,
    collect_distinct_user_series,
    metric_query_fetch_limit,
    reject_truncated_rows,
)
from tripl.core.metrics.fact_conditions import (
    FactOperand,
    breakdown_population_filter,
    config_str,
    filtered_fact_query,
    operand_from_config,
    resolve_batch_operand,
    validate_breakdown_columns,
)
from tripl.core.metrics.windows import (
    DEFAULT_COLLECTION_BUCKETS,
    batch_chunk_interval_code,
    compute_manual_collect_window,
    iter_window_chunks,
    parse_task_datetime,
)
from tripl.jobs.catalog import (
    COLLECT_FACT_METRICS_BATCH,
    COLLECT_METRIC_DEFINITIONS,
    SCORE_PENDING_PROJECT_METRICS,
)
from tripl.metric_monitoring import is_metric_monitored, monitored_metric_criteria
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import (
    MetricComposition,
    MetricKind,
    MetricStatus,
)
from tripl.models.event_metric import EventMetric
from tripl.models.fact_table import FactTable
from tripl.models.metric_definition import (
    COLLECTION_STATUS_RUNNING,
    COLLECTION_STATUS_SUCCESS,
    MetricDefinition,
)
from tripl.models.metric_value import MetricValue
from tripl.models.metric_value_breakdown import MetricValueBreakdown
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.services.alerting.send_queue import queue_delivery
from tripl.services.orgs.active_org_scope import project_in_active_org
from tripl.services.scans.data_source_scope import data_source_out_of_project_scope
from tripl.services.scans.source_freshness import load_metric_settling_delays
from tripl.services.signals.anomaly_lock import lock_project_anomalies
from tripl.worker.exceptions import SoftTimeLimitExceeded
from tripl.worker.registry import worker_task
from tripl.worker.tasks._errors import user_facing_error
from tripl.worker.tasks.metrics._helpers import (
    _build_adapter,
    _demo_projects_held,
    _get_sync_session,
)
from tripl.worker.tasks.metrics.detect import recalculate_collected_metric_anomalies
from tripl.worker.tasks.metrics.dispatch import prepare_metric_deliveries
from tripl.worker.tasks.metrics.metric_rows import (
    _upsert_metric_value_breakdown_rows,
    _upsert_metric_values_rows,
)
from tripl.worker.tasks.notification_producers import (
    MetricSignalBatch,
    produce_notifications,
)

logger = logging.getLogger(__name__)


def event_composition_binding_error(definition: MetricDefinition) -> str | None:
    """Return an error string if an ``event_composition`` metric has missing bindings.

    Distinguishes NULL operand refs (from ``ondelete="SET NULL"``) from a valid
    operand with zero rows so broken metrics fail loudly instead of succeeding
    silently. Returned rather than raised so ``_event_composition_due`` can call it.
    """
    if definition.composition is None:
        return "This metric has no composition set, so there is nothing to compute."
    composition = (
        definition.composition
        if isinstance(definition.composition, MetricComposition)
        else MetricComposition(definition.composition)
    )
    if definition.numerator_event_id is None and definition.numerator_event_type_id is None:
        return (
            "This metric's numerator no longer points at anything. The event or event type "
            "it was defined against has been deleted, so the metric can never produce a "
            "value. Point it at a live event or event type, or delete the metric."
        )
    if composition is MetricComposition.ratio and (
        definition.denominator_event_id is None and definition.denominator_event_type_id is None
    ):
        return (
            "This ratio's denominator no longer points at anything. The event or event type "
            "it was defined against has been deleted, so the metric can never produce a "
            "value. Point it at a live event or event type, or delete the metric."
        )
    return None


def mark_collection_error(definition: MetricDefinition, message: str) -> None:
    """Put one metric into the error state via ``MetricDefinition.mark_collection_error``.

    Kept as a delegator so worker call sites and tests share one implementation;
    does not commit.
    """
    definition.mark_collection_error(message)


# How far back an ``event_composition`` metric reaches on a grid it has never
# stored a value for, in that grid's own interval buckets. Keep far below
# ``METRIC_QUERY_ROW_LIMIT``: a metric that never stores a bucket (denominator
# always zero) re-reads this whole range on every 300 s dispatch, and above the row
# limit it would fail on every run.
EVENT_COMPOSITION_BACKFILL_BUCKETS = 5_000

# Longest breakdown value we persist (matches the breakdown column width).
MAX_BREAKDOWN_VALUE_LENGTH = 500
# Characters of a digest that replace the tail of an over-long value.
_LONG_VALUE_DIGEST_LENGTH = 12
# Pending markers older than the collector tasks' hard time limit cannot belong
# to a collection that is still running, so the periodic sweep may score them.
SCORING_PENDING_STALE_AFTER = timedelta(
    seconds=max(COLLECT_METRIC_DEFINITIONS.time_limit, COLLECT_FACT_METRICS_BATCH.time_limit)
)


def _fact_breakdown_value(raw: object) -> str:
    """Fit a breakdown value into ``MAX_BREAKDOWN_VALUE_LENGTH`` without collisions.

    Appends ``~<sha256[:12]>`` to over-long values instead of bare truncation so
    distinct warehouse strings do not collide in Postgres ``ON CONFLICT`` (fact
    aggregates like avg/ratio cannot be summed) and remain deterministic on re-runs.
    """
    value = str(raw)
    if len(value) <= MAX_BREAKDOWN_VALUE_LENGTH:
        return value
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:_LONG_VALUE_DIGEST_LENGTH]
    keep = MAX_BREAKDOWN_VALUE_LENGTH - _LONG_VALUE_DIGEST_LENGTH - 1
    return f"{value[:keep]}~{digest}"


def _build_metric_value_rows(
    *,
    metric_definition_id: uuid.UUID,
    scan_config_id: uuid.UUID | None,
    values: Mapping[datetime, float | None],
) -> list[dict[str, object]]:
    """Build MetricValue UPSERT rows, dropping ``None`` (divide-by-zero) buckets.

    The ``value`` column is NOT NULL, so a ``None`` bucket cannot be stored; the
    surrounding window-delete clears any prior value so the bucket reads as
    absent rather than ``0``.
    """
    return [
        {
            "id": uuid.uuid4(),
            "metric_definition_id": metric_definition_id,
            "scan_config_id": scan_config_id,
            "bucket": bucket,
            "value": float(value),
        }
        for bucket, value in values.items()
        if value is not None
    ]


def _resolve_value_window(
    session: Session,
    *,
    metric_definition_id: uuid.UUID,
    interval_code: str,
) -> tuple[datetime, datetime]:
    """Resolve ``[time_from, time_to)`` for a fact/sql metric up to the latest boundary.

    Resumes two intervals before ``collection_progress_to`` (clamped to ``time_to``),
    or ``DEFAULT_COLLECTION_BUCKETS`` back on first run. Kept as a module global
    so tests can monkey-patch it.
    """
    delta = get_interval(interval_code).delta
    time_to = floor_to_bucket(datetime.now(UTC), interval_code)
    last_bucket = session.execute(
        select(sa_func.max(MetricValue.bucket)).where(
            MetricValue.metric_definition_id == metric_definition_id,
            MetricValue.scan_config_id.is_(None),
        )
    ).scalar()
    definition = session.get(MetricDefinition, metric_definition_id)
    progress_to = collection_progress_to(
        last_bucket=last_bucket,
        watermark=definition.last_collection_window_to if definition is not None else None,
        delta=delta,
    )
    if progress_to is not None:
        # Overlap by two buckets: the latest completed bucket and the one
        # before it are recomputed for late data.
        effective_progress_to = min(progress_to, time_to)
        time_from = effective_progress_to - delta * 2
    else:
        time_from = time_to - delta * DEFAULT_COLLECTION_BUCKETS
    return time_from, time_to


def _effective_value_window(
    session: Session,
    *,
    metric_definition_id: uuid.UUID,
    interval_code: str,
    window_override: tuple[datetime, datetime] | None,
    manual_backfill: bool = False,
) -> tuple[datetime, datetime]:
    """Return ``window_override`` when provided, else ``_resolve_value_window``.

    With ``manual_backfill=True``, returns ``(min(manual_from, resume_from), manual_to)``
    so a manual refresh sweeping in lagging metrics never skips ahead of their
    backlog when advancing watermarks. Explicit replay windows are honoured verbatim.
    """
    if window_override is None:
        return _resolve_value_window(
            session,
            metric_definition_id=metric_definition_id,
            interval_code=interval_code,
        )
    if not manual_backfill:
        return window_override
    resume_from, _ = _resolve_value_window(
        session,
        metric_definition_id=metric_definition_id,
        interval_code=interval_code,
    )
    manual_from, manual_to = window_override
    return min(manual_from, resume_from), manual_to


def _parse_window_override(
    window_from: str | None, window_to: str | None
) -> tuple[datetime, datetime] | None:
    """Parse optional ISO ``window_from``/``window_to`` overrides into aware datetimes.

    Both bounds are required together; ``None``/``None`` uses the resume window.
    """
    if (window_from is None) != (window_to is None):
        msg = "Both window_from and window_to are required for a manual collection window"
        raise ValueError(msg)
    if window_from is None or window_to is None:
        return None
    time_from = parse_task_datetime(window_from)
    time_to = parse_task_datetime(window_to)
    if time_from >= time_to:
        msg = "window_from must be earlier than window_to"
        raise ValueError(msg)
    return time_from, time_to


def _event_metric_scope(
    event_id: uuid.UUID | None, event_type_id: uuid.UUID | None
) -> ColumnElement[bool]:
    """The event-metric rows of one composition operand: per-event, else per-type."""
    if event_id is not None:
        return EventMetric.event_id == event_id
    return EventMetric.event_type_id == event_type_id


def _event_metric_bounds_by_grid(
    session: Session, scope: ColumnElement[bool]
) -> dict[uuid.UUID, tuple[datetime, datetime]]:
    """The ``(oldest, newest)`` collected bucket of ``scope`` on each scan grid."""
    rows = session.execute(
        select(
            EventMetric.scan_config_id,
            sa_func.min(EventMetric.bucket),
            sa_func.max(EventMetric.bucket),
        )
        .where(scope)
        .group_by(EventMetric.scan_config_id)
    ).all()
    return {
        scan_config_id: (to_utc(oldest), to_utc(newest)) for scan_config_id, oldest, newest in rows
    }


def _read_event_metric_series(
    session: Session,
    scope: ColumnElement[bool],
    *,
    scan_config_id: uuid.UUID,
    floor: datetime,
    ceiling: datetime | None,
) -> dict[datetime, float]:
    """One grid's ``{bucket: count}`` for ``scope`` inside ``[floor, ceiling)``."""
    query = select(EventMetric.bucket, EventMetric.count).where(
        scope,
        EventMetric.scan_config_id == scan_config_id,
        EventMetric.bucket >= floor,
    )
    if ceiling is not None:
        query = query.where(EventMetric.bucket < ceiling)
    return {bucket: float(count) for bucket, count in session.execute(query).all()}


def _composition_stored_bounds_by_grid(
    session: Session, *, metric_definition_id: uuid.UUID
) -> dict[uuid.UUID, tuple[datetime, datetime]]:
    """Return ``{scan_config_id: (min_bucket, max_bucket)}`` stored for a composition metric.

    One grouped query supplying both the forward resume floor and the backward
    backfill frontier.
    """
    rows = session.execute(
        select(
            MetricValue.scan_config_id,
            sa_func.min(MetricValue.bucket),
            sa_func.max(MetricValue.bucket),
        )
        .where(
            MetricValue.metric_definition_id == metric_definition_id,
            MetricValue.scan_config_id.is_not(None),
        )
        .group_by(MetricValue.scan_config_id)
    ).all()
    return {
        scan_config_id: (to_utc(stored_min), to_utc(stored_max))
        for scan_config_id, stored_min, stored_max in rows
        if scan_config_id is not None and stored_min is not None and stored_max is not None
    }


def _composition_series_floor(
    *, stored_max: datetime | None, head_bucket: datetime, delta: timedelta
) -> datetime:
    """Return the oldest bucket for a grid's forward resume region.

    Resumes two buckets before ``stored_max``, at most ``EVENT_COMPOSITION_BACKFILL_BUCKETS``
    before ``head_bucket``. The final clamp keeps the newest source bucket in the region when
    stored values run ahead of a pruned source. ``_composition_backfill_region`` goes older.
    """
    cap = head_bucket - delta * EVENT_COMPOSITION_BACKFILL_BUCKETS
    floor = cap if stored_max is None else max(stored_max - delta * 2, cap)
    return min(floor, head_bucket)


def _composition_backfill_region(
    *,
    stored_min: datetime | None,
    resume_floor: datetime,
    oldest_source: datetime,
    delta: timedelta,
) -> tuple[datetime, datetime] | None:
    """Return one bounded pre-history chunk ``[floor, ceiling)`` below ``stored_min``, or ``None``.

    Steps at most ``EVENT_COMPOSITION_BACKFILL_BUCKETS`` below ``min(stored_min,
    resume_floor)`` down to ``oldest_source`` without overlapping the resume
    region. Does not revisit middle buckets; all-divide-by-zero chunks retry.
    """
    if stored_min is None:
        # Nothing stored on this grid yet — the first-run cap in
        # ``_composition_series_floor`` owns the reach, not this.
        return None
    ceiling = min(stored_min, resume_floor)
    if oldest_source >= ceiling:
        return None
    floor = max(oldest_source, ceiling - delta * EVENT_COMPOSITION_BACKFILL_BUCKETS)
    return floor, ceiling


def _dialect_for_data_source(ds: DataSource) -> SqlDialect:
    """The SQL dialect a data source's filters/queries must be compiled for."""
    try:
        return dialect_for_db_type(ds.db_type)
    except ValueError as exc:
        raise CollectionError(str(exc)) from exc


def _load_fact_table(
    session: Session, fact_table_id: uuid.UUID, *, project_id: uuid.UUID
) -> FactTable:
    """Load a bound FactTable for a fact metric or raise a ``CollectionError``."""
    fact_table = session.get(FactTable, fact_table_id)
    if fact_table is None:
        msg = f"FactTable {fact_table_id} for fact metric not found"
        raise CollectionError(msg)
    if fact_table.project_id != project_id:
        msg = f"FactTable {fact_table_id} does not belong to project {project_id}"
        raise CollectionError(msg)
    if fact_table.data_source_id is None:
        msg = f"FactTable {fact_table_id} has no data source bound"
        raise CollectionError(msg)
    return fact_table


def _metric_breakdown_columns(definition: MetricDefinition) -> list[str]:
    """Return deduplicated breakdown columns (including version/platform) in order.

    Deduplication prevents duplicate ``(bucket, breakdown_value)`` keys inside
    one Postgres ``ON CONFLICT DO UPDATE`` statement.
    """
    breakdown_columns: list[str] = []
    seen: set[str] = set()
    extras = (definition.app_version_column, definition.platform_column)
    for column in (*(definition.breakdown_columns or []), *(extra for extra in extras if extra)):
        if column in seen:
            continue
        seen.add(column)
        breakdown_columns.append(column)
    return breakdown_columns


def _resolve_fact_composition(definition: MetricDefinition) -> MetricComposition:
    """Coerce a fact metric's composition, defaulting an unset value to single."""
    if definition.composition is None:
        return MetricComposition.single
    if isinstance(definition.composition, MetricComposition):
        return definition.composition
    return MetricComposition(definition.composition)


# ── batched fact collection ──────────────────────────────────────────────────
#
# Every fact metric of a fact table shares ONE multi-aggregate scan (plus one scan
# per distinct breakdown dimension). A metric's row filter becomes a per-aggregate
# conditional, so metrics with different filters still share the scan (all but a
# limited breakdown's, see ``_BreakdownScanKey``).


# A breakdown scan is keyed by (fact table, column, values_limit, ranking window,
# ranking filter). A limited breakdown folds its tail into "Other", so it can only be
# shared by metrics that rank the same rows: same limit, same collection window, same
# row filter. An unlimited one ranks nothing and keeps ``None`` for both, sharing one
# scan across windows and filters. The per-spec aggregate columns are layered on top of
# the shared GROUP BY.
_BreakdownScanKey = tuple[uuid.UUID, str, int | None, tuple[datetime, datetime] | None, str | None]


def _breakdown_scan_key(
    fact_table_id: uuid.UUID,
    column: str,
    values_limit: int | None,
    window: tuple[datetime, datetime],
    operand_filters: Sequence[str | None],
) -> _BreakdownScanKey:
    """The shared breakdown scan a metric's ``column`` breakdown reads from."""
    return (
        fact_table_id,
        column,
        values_limit,
        window if values_limit is not None else None,
        breakdown_population_filter(operand_filters, values_limit=values_limit),
    )


@dataclass(frozen=True)
class _BreakdownPlan:
    """One breakdown dimension a metric reads from a shared scan."""

    column: str
    scan_key: _BreakdownScanKey
    #: One key per operand, in operand order.
    spec_keys: tuple[str, ...]


@dataclass(frozen=True)
class _MetricPlan:
    """Which shared aggregates one metric is assembled from."""

    definition: MetricDefinition
    #: ``(fact table, spec key)``: one operand, or a ratio's numerator and denominator.
    operands: tuple[tuple[uuid.UUID, str], ...]
    window: tuple[datetime, datetime]
    breakdowns: tuple[_BreakdownPlan, ...]


@dataclass
class _SharedScan:
    """One shared warehouse scan: planned aggregates, then what they returned."""

    #: Cells before the aggregates in a row: the bucket, then a breakdown's value
    #: and ``is_other``.
    group_columns: int
    registry: SpecRegistry = field(default_factory=SpecRegistry)
    #: Every chunk's rows, one cell per registered spec after the group columns.
    #: Chunks are interval-aligned, so no bucket straddles two of them.
    rows: list[tuple[object, ...]] = field(default_factory=list)
    #: Failures by spec key.
    errors: dict[str, Exception] = field(default_factory=dict)

    def position(self, key: str) -> int:
        """Where ``key``'s aggregate sits in a row."""
        return self.group_columns + [spec.key for spec in self.registry.specs].index(key)


@dataclass
class _GroupScans:
    """Every shared scan of one interval group."""

    interval_code: str
    facts: defaultdict[uuid.UUID, _SharedScan] = field(
        default_factory=lambda: defaultdict(lambda: _SharedScan(group_columns=1))
    )
    breakdowns: defaultdict[_BreakdownScanKey, _SharedScan] = field(
        default_factory=lambda: defaultdict(lambda: _SharedScan(group_columns=3))
    )

    def error_for(self, plan: _MetricPlan) -> Exception | None:
        """The first failure among the aggregates ``plan`` reads, main series first."""
        reads = [(self.facts[table_id], key) for table_id, key in plan.operands]
        reads += [
            (self.breakdowns[breakdown.scan_key], key)
            for breakdown in plan.breakdowns
            for key in breakdown.spec_keys
        ]
        return next((scan.errors[key] for scan, key in reads if key in scan.errors), None)

    def series(
        self, fact_table_id: uuid.UUID, key: str, window: tuple[datetime, datetime]
    ) -> dict[datetime, float]:
        """One aggregate's per-bucket values inside ``window``; a NULL cell is absent."""
        scan = self.facts[fact_table_id]
        position = scan.position(key)
        values: dict[datetime, float] = {}
        for row in scan.rows:
            # Both cells were coerced by ``_scan_fact_chunk``.
            bucket = cast("datetime", row[0])
            cell = cast("float | None", row[position])
            if cell is not None and window[0] <= bucket < window[1]:
                values[bucket] = cell
        return values


def _stamp_metric_success(
    session: Session,
    definition: MetricDefinition,
    *,
    collected_at: datetime,
    window_to: datetime | None,
    mark_scoring_pending: bool,
) -> None:
    """Commit a metric's stored values with its success, watermark and pending scoring.

    ``collected_at`` is the clock an interrupted scoring pass is later judged at, and
    metrics sharing it are scored and announced together. Compositions are never
    marked: their scan scores them.
    """
    definition.last_collected_at = collected_at
    if window_to is not None and (
        definition.last_collection_window_to is None
        or to_utc(window_to) > to_utc(definition.last_collection_window_to)
    ):
        definition.last_collection_window_to = window_to
    definition.last_collection_status = COLLECTION_STATUS_SUCCESS
    definition.last_collection_error = None
    if (
        mark_scoring_pending
        and _metric_kind(definition) is not MetricKind.event_composition
        and is_metric_monitored(definition)
    ):
        definition.scoring_pending_since = collected_at
    session.commit()


def _clear_scoring_pending_markers(
    session: Session, markers: Mapping[uuid.UUID, datetime | None]
) -> None:
    """Clear the pending markers that still hold the value read under the anomaly lock.

    A fresher marker belongs to a concurrent collection that is not scored yet.
    ``updated_at`` stays: it is the activity time of a ``running`` collection.
    """
    pending = [(metric_id, since) for metric_id, since in markers.items() if since is not None]
    if pending:
        session.execute(
            sa_update(MetricDefinition)
            .where(tuple_(MetricDefinition.id, MetricDefinition.scoring_pending_since).in_(pending))
            .values(scoring_pending_since=None, updated_at=MetricDefinition.updated_at)
            .execution_options(synchronize_session=False)
        )


def _score_and_alert(
    session: Session,
    project_id: uuid.UUID,
    metric_ids: Sequence[uuid.UUID],
    *,
    dispatch_alerts: bool,
    pending_since: datetime | None = None,
) -> list[uuid.UUID]:
    """Score collected metrics and dispatch their alerts in one transaction.

    Takes the project anomaly lock before any savepoint so a rolled-back scoring
    savepoint cannot release it on PostgreSQL; the commit ends the lock so two
    project locks are never held together. Metrics whose scoring fails are left
    out of dispatch so their open incidents stay open.

    ``pending_since`` finishes the interrupted pass of that marker at its own clock,
    skipping metrics that no longer carry it. It is tried once: any failure or time
    limit after the lock drops the marker, or a broken project would loop forever.
    """
    if not metric_ids:
        return []
    markers: dict[uuid.UUID, datetime | None] = {}
    try:
        lock_project_anomalies(session, project_id)
        found = select(MetricDefinition.id, MetricDefinition.scoring_pending_since).where(
            MetricDefinition.id.in_(metric_ids)
        )
        if pending_since is not None:
            found = found.where(
                MetricDefinition.scoring_pending_since == pending_since,
                *monitored_metric_criteria(),
            )
        markers.update((metric_id, since) for metric_id, since in session.execute(found))

        # One clock for both steps: a bucket that settles in between was not scored,
        # and dispatch would read it as a recovery.
        scored_at = to_utc(pending_since) if pending_since is not None else datetime.now(UTC)
        scored_ids: list[uuid.UUID] = []
        for metric_id in metric_ids:
            if metric_id not in markers:
                continue
            try:
                with session.begin_nested():
                    recalculate_collected_metric_anomalies(session, metric_id, now=scored_at)
                scored_ids.append(metric_id)
            except SoftTimeLimitExceeded:
                raise
            except Exception:
                logger.exception("Anomaly scoring failed for collected metric %s", metric_id)

        finished = markers
        if dispatch_alerts and scored_ids:
            try:
                with session.begin_nested():
                    delivery_ids = prepare_metric_deliveries(
                        session, project_id, scored_ids, scored_at=scored_at
                    )
                    for delivery_id in delivery_ids:
                        queue_delivery(session, delivery_id)
            except SoftTimeLimitExceeded:
                raise
            except Exception:
                logger.exception(
                    "Alert dispatch failed for collected metrics %s in project %s",
                    scored_ids,
                    project_id,
                )
                if pending_since is None:
                    # Left for one more try by ``_finish_pending_scoring``.
                    finished = {key: markers[key] for key in markers.keys() - set(scored_ids)}
        _clear_scoring_pending_markers(session, finished)

        session.commit()
        cache.sync_delete_prefix(cache.prefix_signals(project_id))
    except Exception as exc:
        session.rollback()
        timed_out = isinstance(exc, SoftTimeLimitExceeded)
        if not timed_out:
            logger.exception("Anomaly scoring/dispatch failed for project %s", project_id)
        if pending_since is not None:
            _clear_scoring_pending_markers(session, markers)
            session.commit()
        if timed_out:
            raise
        return []

    # Best-effort after commit (matching scan runs) so a notification failure
    # cannot roll back anomalies or deliveries; demo builds stay quiet with alerts.
    if dispatch_alerts and scored_ids:
        produce_notifications(
            session,
            "metric_signals",
            MetricSignalBatch(
                project_id=project_id,
                metric_ids=tuple(scored_ids),
                scored_at=scored_at,
            ),
        )
    return scored_ids


def _finish_pending_scoring(session: Session, scope: ColumnElement[bool]) -> int:
    """Score and alert the interrupted passes in ``scope``; the number of metrics scored.

    Each pass runs at the clock of its own collection, oldest first. A collection
    calls it before storing newer values, which would hide the older pass's anomaly.
    """
    pending = session.execute(
        select(
            MetricDefinition.project_id,
            MetricDefinition.scoring_pending_since,
            MetricDefinition.id,
        )
        .where(
            scope,
            MetricDefinition.scoring_pending_since.is_not(None),
            *monitored_metric_criteria(),
        )
        .order_by(
            MetricDefinition.project_id,
            MetricDefinition.scoring_pending_since,
            MetricDefinition.id,
        )
    ).all()
    scored = 0
    for (project_id, pending_since), rows in groupby(pending, key=lambda row: (row[0], row[1])):
        scored += len(
            _score_and_alert(
                session,
                project_id,
                [metric_id for _project_id, _since, metric_id in rows],
                dispatch_alerts=True,
                pending_since=pending_since,
            )
        )
    return scored


@worker_task(SCORE_PENDING_PROJECT_METRICS)
def score_pending_project_metrics(project_id: str) -> dict[str, int]:
    """Score and alert metrics of one project whose scoring was interrupted.

    Checks the organization, demo hold and detection settings again: they can change
    while the job is queued.
    """
    project_uuid = uuid.UUID(project_id)
    now = datetime.now(UTC)
    session = _get_sync_session()
    try:
        if (
            session.scalar(
                select(Project.id).where(Project.id == project_uuid, project_in_active_org())
            )
            is None
            or _demo_projects_held(session, {project_uuid}, now=now)
            or project_uuid not in load_metric_settling_delays(session, [project_uuid])
        ):
            return {"scored": 0}
        scope = and_(
            MetricDefinition.project_id == project_uuid,
            MetricDefinition.scoring_pending_since <= now - SCORING_PENDING_STALE_AFTER,
        )
        return {"scored": _finish_pending_scoring(session, scope)}
    finally:
        session.close()


def _stamp_batch_dependency_error(session: Session, definition: MetricDefinition) -> None:
    """Mark the clicked metric errored when a batch sibling fails, keeping its committed data.

    The UI watcher polls this metric; overwrite only status/error without rolling
    back its already-committed values or watermark.
    """
    mark_collection_error(
        definition, "One or more dependent metrics failed during the shared collection batch"
    )
    session.commit()


def _stamp_metric_error(session: Session, definition: MetricDefinition, exc: Exception) -> None:
    """Roll back any partial writes for one metric and persist a sanitized error."""
    try:
        session.rollback()
        mark_collection_error(definition, user_facing_error(exc))
        session.commit()
    except SoftTimeLimitExceeded:
        raise
    except Exception:  # pragma: no cover - best-effort status write  # noqa: BLE001
        session.rollback()


def _stamp_unfinished_metrics(
    session: Session, metric_ids: Sequence[uuid.UUID], exc: Exception
) -> None:
    """Error out every metric of an aborted batch that is still marked ``running``.

    The marker is read back from the database, so a metric whose result was
    committed before the abort keeps it.
    """
    session.rollback()
    for definition in session.scalars(
        select(MetricDefinition).where(
            MetricDefinition.id.in_(metric_ids),
            MetricDefinition.last_collection_status == COLLECTION_STATUS_RUNNING,
        )
    ).all():
        _stamp_metric_error(session, definition, exc)


def _release_skipped_metrics(session: Session, definitions: Sequence[MetricDefinition]) -> None:
    """Drop the dispatch marker of metrics this task will not collect.

    The dispatcher marks a metric ``running`` before the task starts, and that
    marker blocks every later collection until it goes stale.
    """
    marked = [d for d in definitions if d.last_collection_status == COLLECTION_STATUS_RUNNING]
    if not marked:
        return
    for definition in marked:
        definition.last_collection_status = None
    session.commit()


@dataclass
class _FactBatchContext:
    """Lazily-built fact-table / data-source / adapter caches for one batch."""

    session: Session
    #: Fact tables cleared by ``_load_fact_table``; :meth:`resolve` re-checks
    #: ``project_id`` on cache hit because one batch can mix projects.
    fact_tables: dict[uuid.UUID, FactTable] = field(default_factory=dict)
    adapters: dict[uuid.UUID, BaseAdapter] = field(default_factory=dict)
    columns: dict[uuid.UUID, set[str]] = field(default_factory=dict)
    dialects: dict[uuid.UUID, SqlDialect] = field(default_factory=dict)
    #: Why a data source could not be opened: its other metrics fail at once
    #: instead of each waiting out the connect timeout.
    unreachable: dict[uuid.UUID, Exception] = field(default_factory=dict)
    #: ``(data_source_id, project_id)`` pairs cleared by
    #: ``_reject_foreign_data_source``; keyed by both because one batch can mix
    #: projects sharing a cached adapter.
    scoped: set[tuple[uuid.UUID, uuid.UUID]] = field(default_factory=set)

    def resolve(
        self, fact_table_id: uuid.UUID, *, project_id: uuid.UUID
    ) -> tuple[FactTable, BaseAdapter]:
        fact_table = self.fact_tables.get(fact_table_id)
        # A cached table is reused only for its own project; for any other the
        # load runs again and ``_load_fact_table`` refuses it.
        if fact_table is None or fact_table.project_id != project_id:
            fact_table = _load_fact_table(self.session, fact_table_id, project_id=project_id)
            self.fact_tables[fact_table.id] = fact_table
        # ``_load_fact_table`` rejects a fact table without a bound data source.
        data_source_id = fact_table.data_source_id
        assert data_source_id is not None
        adapter = self.adapters.get(data_source_id)
        scope_key = (data_source_id, project_id)
        if adapter is None or scope_key not in self.scoped:
            ds = self.session.get(DataSource, data_source_id)
            if ds is None:
                msg = "DataSource for fact metric not found"
                raise CollectionError(msg)
            # Before the credential is opened, and again for a project that has
            # not been cleared for this source yet — see ``scoped`` above. The
            # repeat ``session.get`` costs no query: the row is already in the
            # session's identity map.
            _reject_foreign_data_source(self.session, project_id=project_id, data_source=ds)
            self.scoped.add(scope_key)
            if adapter is None:
                if data_source_id in self.unreachable:
                    raise self.unreachable[data_source_id]
                try:
                    adapter = _open_probed_adapter(ds)
                except Exception as exc:
                    self.unreachable[data_source_id] = exc
                    raise
                self.adapters[data_source_id] = adapter
                # Cached under the same key as the adapter: the dialect a filter must be
                # compiled for is a property of the data source, not of the fact table.
                self.dialects[data_source_id] = _dialect_for_data_source(ds)
        return fact_table, adapter

    def adapter_for(self, fact_table: FactTable) -> BaseAdapter:
        """Return the cached adapter that serves ``fact_table``'s data source."""
        data_source_id = fact_table.data_source_id
        assert data_source_id is not None
        return self.adapters[data_source_id]

    def dialect_for(self, fact_table: FactTable) -> SqlDialect:
        """Return the SQL dialect ``fact_table``'s data source must be compiled for."""
        data_source_id = fact_table.data_source_id
        assert data_source_id is not None
        return self.dialects[data_source_id]

    def allowed_columns(self, fact_table: FactTable, adapter: BaseAdapter) -> set[str]:
        cached = self.columns.get(fact_table.id)
        if cached is None:
            cached = {column.name for column in adapter.get_columns(fact_table.sql)}
            self.columns[fact_table.id] = cached
        return cached

    def close(self) -> None:
        for adapter in self.adapters.values():
            adapter.close()


def _fact_metric_operands(definition: MetricDefinition) -> tuple[FactOperand, ...]:
    """The operands a fact metric aggregates: one, or a ratio's two in order."""
    config = definition.config or {}
    if _resolve_fact_composition(definition) is MetricComposition.ratio:
        numerator = config.get("numerator")
        denominator = config.get("denominator")
        if not isinstance(numerator, Mapping) or not isinstance(denominator, Mapping):
            msg = "ratio fact metric requires numerator and denominator operands in config"
            raise CollectionError(msg)
        return operand_from_config(numerator), operand_from_config(denominator)
    if definition.aggregation is None:
        msg = "single fact metric requires an aggregation"
        raise CollectionError(msg)
    if definition.fact_table_id is None:
        msg = "fact metric requires a fact_table_id"
        raise CollectionError(msg)
    return (
        operand_from_config(
            {
                **config,
                "fact_table_id": str(definition.fact_table_id),
                "aggregation": definition.aggregation,
            }
        ),
    )


def _plan_metric(
    context: _FactBatchContext,
    scans: _GroupScans,
    *,
    definition: MetricDefinition,
    window: tuple[datetime, datetime],
) -> _MetricPlan:
    """Validate one metric and register its aggregates in the group's shared scans."""
    operands: list[tuple[uuid.UUID, str]] = []
    aggregates: list[SpecDedupKey] = []
    allowed_columns: set[str] = set()
    for operand in _fact_metric_operands(definition):
        fact_table, adapter = context.resolve(
            operand.fact_table_id, project_id=definition.project_id
        )
        allowed_columns = context.allowed_columns(fact_table, adapter)
        measure, filter_sql = resolve_batch_operand(
            operand,
            fact_table=fact_table,
            allowed_columns=allowed_columns,
            dialect=context.dialect_for(fact_table),
        )
        key = scans.facts[fact_table.id].registry.register(
            aggregation=operand.aggregation, measure=measure, filter_sql=filter_sql
        )
        aggregates.append((operand.aggregation, measure, filter_sql))
        operands.append((fact_table.id, key))

    breakdowns: list[_BreakdownPlan] = []
    breakdown_columns = _metric_breakdown_columns(definition)
    if breakdown_columns:
        fact_table_id = operands[0][0]
        if any(table_id != fact_table_id for table_id, _key in operands):
            msg = (
                "ratio fact metric breakdowns require numerator and denominator "
                "to use the same fact table"
            )
            raise CollectionError(msg)
        validate_breakdown_columns(breakdown_columns, allowed_columns=allowed_columns)
        for column in breakdown_columns:
            scan_key = _breakdown_scan_key(
                fact_table_id,
                column,
                definition.breakdown_values_limit,
                window,
                [filter_sql for _aggregation, _measure, filter_sql in aggregates],
            )
            registry = scans.breakdowns[scan_key].registry
            spec_keys = tuple(
                registry.register(aggregation=aggregation, measure=measure, filter_sql=filter_sql)
                for aggregation, measure, filter_sql in aggregates
            )
            breakdowns.append(_BreakdownPlan(column, scan_key, spec_keys))

    return _MetricPlan(
        definition=definition,
        operands=tuple(operands),
        window=window,
        breakdowns=tuple(breakdowns),
    )


def _combine_series(
    series: Sequence[dict[datetime, float]],
) -> Mapping[datetime, float | None]:
    """A metric's values from its operands' series: the series itself, or the ratio."""
    if len(series) == 1:
        return series[0]
    numerator, denominator = series
    return evaluate_composition(
        MetricComposition.ratio, numerator=numerator, denominator=denominator
    )


def _combine_cells(cells: Sequence[object]) -> float | None:
    """One breakdown value from its operands' cells, ``None`` when it has none.

    A NULL cell is an absent value for a single operand and a zero side of a ratio,
    the reading ``evaluate_composition`` gives an absent bucket.
    """
    if len(cells) == 1:
        return None if cells[0] is None else coerce_value(cells[0])
    numerator, denominator = (0.0 if cell is None else coerce_value(cell) for cell in cells)
    return None if denominator == 0 else numerator / denominator


def _assemble_metric(session: Session, scans: _GroupScans, plan: _MetricPlan) -> tuple[int, int]:
    """Write one metric's values + breakdowns from the shared scan results.

    Returns ``(values_written, breakdown_values_written)``.
    """
    metric_id = plan.definition.id
    time_from, time_to = plan.window
    values = _combine_series(
        [scans.series(table_id, key, plan.window) for table_id, key in plan.operands]
    )
    delete_window(
        session, MetricValue, time_from, time_to, MetricValue.metric_definition_id == metric_id
    )
    values_written = _upsert_metric_values_rows(
        session,
        rows=_build_metric_value_rows(
            metric_definition_id=metric_id, scan_config_id=None, values=values
        ),
    )
    if not plan.breakdowns:
        return values_written, 0

    breakdown_rows: list[dict[str, object]] = []
    for breakdown in plan.breakdowns:
        scan = scans.breakdowns[breakdown.scan_key]
        positions = [scan.position(key) for key in breakdown.spec_keys]
        for row in scan.rows:
            bucket = coerce_bucket(row[0], scans.interval_code)
            if not (time_from <= bucket < time_to):
                continue
            value = _combine_cells([row[position] for position in positions])
            if value is None:
                continue
            breakdown_rows.append(
                {
                    "id": uuid.uuid4(),
                    "metric_definition_id": metric_id,
                    "scan_config_id": None,
                    "bucket": bucket,
                    "breakdown_column": breakdown.column,
                    "breakdown_value": _fact_breakdown_value(row[1]),
                    "is_other": bool(row[2]),
                    "value": value,
                }
            )
    delete_window(
        session,
        MetricValueBreakdown,
        time_from,
        time_to,
        MetricValueBreakdown.metric_definition_id == metric_id,
    )
    return values_written, _upsert_metric_value_breakdown_rows(session, rows=breakdown_rows)


# Driver error classes that report the warehouse or the connection rather than the
# statement, by name: the drivers are optional dependencies that share no base class.
_WAREHOUSE_FAILURE_CLASSES = frozenset(
    {
        # DB-API: disconnects, server-side timeouts, exhausted resources.
        "OperationalError",
        "InterfaceError",
        # Trino's HTTP layer.
        "HttpError",
        # google.api_core: auth, quota and 5xx answers.
        "Unauthorized",
        "Forbidden",
        "TooManyRequests",
        "ServerError",
        "RetryError",
    }
)
# ClickHouse reports these as a plain ``DatabaseError``, told apart only by code:
# TIMEOUT_EXCEEDED, TOO_MANY_SIMULTANEOUS_QUERIES, MEMORY_LIMIT_EXCEEDED.
_CLICKHOUSE_RESOURCE_CODES = frozenset({159, 202, 241})


def _is_query_error(exc: Exception) -> bool:
    """Whether one aggregate of a shared scan can be what made the scan fail.

    False for a failure every narrower scan would repeat (an outage, a timeout, a
    row limit), where rescanning per aggregate only multiplies the load. ``OSError``
    covers ``TimeoutError``, ``ConnectionError`` and every ``requests`` exception.
    """
    if isinstance(exc, (CollectionError, OSError)):
        return False
    if _WAREHOUSE_FAILURE_CLASSES.intersection(cls.__name__ for cls in type(exc).__mro__):
        return False
    return not (
        type(exc).__module__.startswith("clickhouse_connect.")
        and getattr(exc, "code", None) in _CLICKHOUSE_RESOURCE_CODES
    )


_ScanResult = tuple[list[str], list[tuple[object, ...]]]


def _scan_isolating_bad_specs(
    adapter: BaseAdapter,
    *,
    fact_table: FactTable,
    specs: Sequence[AggregateSpec],
    errors: dict[str, Exception],
    group_columns: int,
    scan: Callable[[list[AggregateSpec]], _ScanResult],
) -> list[tuple[object, ...]]:
    """Run one shared scan, isolating query failures to the specs that cause them.

    Reruns per spec on query errors and records failures in ``errors`` (skipped
    in later chunks so remaining specs stay shared). Returns ``group_columns``
    plus one cell per spec (``None`` for failed specs).
    """
    live = [spec for spec in specs if spec.key not in errors]
    if not live:
        return []
    try:
        # Refresh the adapter's column allowlist for THIS fact table's query (a
        # shared adapter serves several fact tables in turn).
        adapter.get_columns(fact_table.sql)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        logger.exception("Column lookup failed for fact table %s", fact_table.id)
        errors.update((spec.key, exc) for spec in live)
        return []
    try:
        col_names, rows = scan(live)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        logger.exception("Shared scan failed for fact table %s", fact_table.id)
        if len(live) == 1 or not _is_query_error(exc):
            errors.update((spec.key, exc) for spec in live)
            return []
    else:
        if len(live) == len(specs):
            return rows
        index = {name: position for position, name in enumerate(col_names)}
        cells = [index.get(spec.key) for spec in specs]
        return [
            (*row[:group_columns], *(None if cell is None else row[cell] for cell in cells))
            for row in rows
        ]

    merged: dict[tuple[object, ...], list[object]] = {}
    for attempt, spec in enumerate(live):
        try:
            _names, rows = scan([spec])
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            logger.exception("Scan of %s failed for fact table %s", spec, fact_table.id)
            if not _is_query_error(exc):
                errors.update((other.key, exc) for other in live[attempt:])
                break
            errors[spec.key] = exc
            continue
        position = specs.index(spec)
        for row in rows:
            merged.setdefault(tuple(row[:group_columns]), [None] * len(specs))[position] = row[-1]
    return [(*group, *values) for group, values in merged.items()]


def _scan_fact_chunk(
    adapter: BaseAdapter,
    fact_table: FactTable,
    interval_code: str,
    chunk: tuple[datetime, datetime],
    specs: list[AggregateSpec],
) -> _ScanResult:
    """One multi-aggregate scan of a fact table over one chunk."""
    col_names, rows = adapter.get_time_bucketed_multi_aggregate(
        fact_table.sql,
        fact_table.timestamp_column,
        interval_code,
        specs,
        *chunk,
        limit=metric_query_fetch_limit(),
    )
    rows = reject_truncated_rows(
        rows,
        what=f"Batched fact aggregate for fact table {fact_table.id}",
        chunk_from=chunk[0],
        chunk_to=chunk[1],
    )
    # Coerced here so a cell that is not a number fails the scan that produced it,
    # and is then blamed on its own aggregate like any other query error.
    return col_names, [
        (
            coerce_bucket(row[0], interval_code),
            *(None if cell is None else coerce_value(cell) for cell in row[1:]),
        )
        for row in rows
    ]


def _scan_fact_breakdown_chunk(
    adapter: BaseAdapter,
    fact_table: FactTable,
    interval_code: str,
    chunk: tuple[datetime, datetime],
    column: str,
    values_limit: int | None,
    ranking_filter: str | None,
    specs: list[AggregateSpec],
) -> _ScanResult:
    """One multi-aggregate breakdown scan of a fact table over one chunk."""
    col_names, rows = adapter.get_time_bucketed_multi_aggregate_breakdown(
        filtered_fact_query(fact_table.sql, ranking_filter),
        fact_table.timestamp_column,
        interval_code,
        column,
        specs,
        *chunk,
        values_limit=values_limit,
        limit=metric_query_fetch_limit(),
    )
    return col_names, reject_truncated_rows(
        rows,
        what=f"Batched fact breakdown {column!r}",
        chunk_from=chunk[0],
        chunk_to=chunk[1],
    )


def _plan_fact_metrics(
    context: _FactBatchContext,
    scans: _GroupScans,
    totals: dict[str, int],
    *,
    definitions: Sequence[MetricDefinition],
    window_override: tuple[datetime, datetime] | None,
    manual_backfill: bool,
    completion_metric_id: uuid.UUID | None,
) -> tuple[list[_MetricPlan], tuple[MetricDefinition, Exception] | None]:
    """Plan every metric of the group, stamping the ones that cannot be planned.

    The completion metric's own failure is returned instead: the UI polls it, so
    it is stamped once every sibling is written.
    """
    plans: list[_MetricPlan] = []
    completion_error: tuple[MetricDefinition, Exception] | None = None
    for definition in definitions:
        try:
            window = _effective_value_window(
                context.session,
                metric_definition_id=definition.id,
                interval_code=scans.interval_code,
                window_override=window_override,
                manual_backfill=manual_backfill,
            )
            plans.append(_plan_metric(context, scans, definition=definition, window=window))
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            logger.exception("Batch planning failed for metric %s", definition.id)
            if definition.id == completion_metric_id:
                completion_error = (definition, exc)
            else:
                _stamp_metric_error(context.session, definition, exc)
            totals["errors"] += 1
    return plans, completion_error


def _run_shared_scans(
    context: _FactBatchContext,
    scans: _GroupScans,
    *,
    covering: tuple[datetime, datetime],
    chunks: Sequence[tuple[datetime, datetime]],
) -> None:
    """Run every planned scan chunk by chunk, collecting rows and per-spec failures."""
    # One ranking block per adapter spans the whole chunk loop, so each top-N
    # pre-query runs once rather than once per chunk. The window it ranks over
    # is set per limited breakdown scan below — the scan's metric window, not
    # this covering one; the outer window only owns the cache.
    with ExitStack() as ranking:
        for group_adapter in context.adapters.values():
            ranking.enter_context(rank_top_n_once(group_adapter, *covering))
        for chunk in chunks:
            for fact_table_id, scan in scans.facts.items():
                fact_table = context.fact_tables[fact_table_id]
                adapter = context.adapter_for(fact_table)
                scan.rows += _scan_isolating_bad_specs(
                    adapter,
                    fact_table=fact_table,
                    specs=scan.registry.specs,
                    errors=scan.errors,
                    group_columns=scan.group_columns,
                    scan=partial(_scan_fact_chunk, adapter, fact_table, scans.interval_code, chunk),
                )
            for scan_key in scans.breakdowns:
                _run_breakdown_scan(context, scans, scan_key, chunk)


def _run_breakdown_scan(
    context: _FactBatchContext,
    scans: _GroupScans,
    scan_key: _BreakdownScanKey,
    chunk: tuple[datetime, datetime],
) -> None:
    """Run one shared breakdown scan over one chunk."""
    fact_table_id, column, values_limit, rank_window, ranking_filter = scan_key
    # A limited scan serves only metrics sharing ``rank_window``, so chunks
    # outside it would be read only to be clipped away.
    if rank_window is not None and not (chunk[0] < rank_window[1] and rank_window[0] < chunk[1]):
        return
    scan = scans.breakdowns[scan_key]
    main = scans.facts[fact_table_id]
    # A metric whose main series failed never reads its breakdown, so its
    # aggregates stay out of the breakdown scan too.
    for spec in scan.registry.specs:
        main_error = main.errors.get(main.registry.key_of(spec) or "")
        if main_error is not None:
            scan.errors.setdefault(spec.key, main_error)
    fact_table = context.fact_tables[fact_table_id]
    adapter = context.adapter_for(fact_table)
    ranking = rank_top_n_once(adapter, *rank_window) if rank_window is not None else nullcontext()
    with ranking:
        scan.rows += _scan_isolating_bad_specs(
            adapter,
            fact_table=fact_table,
            specs=scan.registry.specs,
            errors=scan.errors,
            group_columns=scan.group_columns,
            scan=partial(
                _scan_fact_breakdown_chunk,
                adapter,
                fact_table,
                scans.interval_code,
                chunk,
                column,
                values_limit,
                ranking_filter,
            ),
        )


def _write_fact_metrics(
    session: Session,
    scans: _GroupScans,
    plans: Sequence[_MetricPlan],
    totals: dict[str, int],
    *,
    completion_metric_id: uuid.UUID | None,
    prior_errors: int,
    dispatch_alerts: bool = True,
) -> None:
    """Store, stamp, score and alert planned metrics per project, completion last."""
    entries = [(plan, plan.definition.project_id, plan.definition.id) for plan in plans]
    completion_project_id = next(
        (
            project_id
            for _plan, project_id, metric_id in entries
            if metric_id == completion_metric_id
        ),
        None,
    )
    by_project: defaultdict[uuid.UUID, list[tuple[_MetricPlan, uuid.UUID]]] = defaultdict(list)
    for plan, project_id, metric_id in entries:
        by_project[project_id].append((plan, metric_id))

    for project_id in sorted(by_project, key=lambda pid: (pid == completion_project_id, str(pid))):
        written_ids: list[uuid.UUID] = []
        collected_at = datetime.now(UTC)
        for plan, metric_id in sorted(
            by_project[project_id],
            key=lambda item: (item[1] == completion_metric_id, str(item[1])),
        ):
            try:
                error = scans.error_for(plan)
                if error is not None:
                    raise error
                values_written, breakdown_written = _assemble_metric(session, scans, plan)
                _stamp_metric_success(
                    session,
                    plan.definition,
                    collected_at=collected_at,
                    window_to=plan.window[1],
                    mark_scoring_pending=dispatch_alerts,
                )
                totals["collected"] += 1
                totals["values"] += values_written
                totals["breakdown_values"] += breakdown_written
                # The clicked metric carries the batch's outcome to the UI, but its
                # own rows are already committed above and stay that way: a sibling
                # metric failing is not a reason to discard data this metric
                # collected correctly.
                if metric_id == completion_metric_id and prior_errors + totals["errors"] > 0:
                    _stamp_batch_dependency_error(session, plan.definition)
                written_ids.append(metric_id)
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:
                logger.exception("Batch assembly failed for metric %s", metric_id)
                _stamp_metric_error(session, plan.definition, exc)
                totals["errors"] += 1
        _score_and_alert(session, project_id, written_ids, dispatch_alerts=dispatch_alerts)


def _run_fact_interval_group(
    session: Session,
    *,
    definitions: list[MetricDefinition],
    interval_spec: IntervalSpec,
    window_override: tuple[datetime, datetime] | None = None,
    manual_backfill: bool = False,
    completion_metric_id: uuid.UUID | None = None,
    prior_errors: int = 0,
    dispatch_alerts: bool = True,
) -> dict[str, int]:
    """Collect one interval group's fact metrics via shared multi-aggregate scans.

    Scans once per fact table and breakdown key over a covering window, isolating
    bad-filter specs per aggregate. Writes each metric over its own window. With
    ``manual_backfill`` that window never starts later than the metric's resume point.
    """
    context = _FactBatchContext(session=session)
    scans = _GroupScans(interval_code=interval_spec.code)
    totals = {
        "metrics": len(definitions),
        "collected": 0,
        "errors": 0,
        "values": 0,
        "breakdown_values": 0,
    }
    try:
        plans, completion_error = _plan_fact_metrics(
            context,
            scans,
            totals,
            definitions=definitions,
            window_override=window_override,
            manual_backfill=manual_backfill,
            completion_metric_id=completion_metric_id,
        )
        if plans:
            covering = (
                min(plan.window[0] for plan in plans),
                max(plan.window[1] for plan in plans),
            )
            # Chunked by the smallest ``replay_chunk_interval`` of the group: on a
            # fine interval one bucketed scan of the whole window could outlast the
            # soft time limit. Only a limited breakdown's top-N ranking pre-query,
            # an un-bucketed GROUP BY, spans its metric's whole window.
            chunks = iter_window_chunks(
                *covering,
                interval_delta=interval_spec.delta,
                chunk_interval_code=batch_chunk_interval_code(definitions),
            )
            _run_shared_scans(context, scans, covering=covering, chunks=chunks)
            _write_fact_metrics(
                session,
                scans,
                plans,
                totals,
                completion_metric_id=completion_metric_id,
                prior_errors=prior_errors,
                dispatch_alerts=dispatch_alerts,
            )
        if completion_error is not None:
            _stamp_metric_error(session, *completion_error)
        return totals
    finally:
        context.close()


def _reject_foreign_data_source(
    session: Session,
    *,
    project_id: uuid.UUID,
    data_source: DataSource,
) -> None:
    """Raise ``CollectionError`` if ``data_source`` is outside ``project_id``'s scope.

    Enforces :func:`data_source_out_of_project_scope` at collection time for both
    ``sql`` and ``fact`` credentials so legacy or cross-project bindings fail
    loudly instead of running under a foreign credential.
    """
    scanning_project_ids: set[uuid.UUID] = set()
    if data_source.project_id is None:
        scanning_project_ids = set(
            session.scalars(
                select(ScanConfig.project_id).where(ScanConfig.data_source_id == data_source.id)
            ).all()
        )
    project_org_id = session.scalar(select(Project.organization_id).where(Project.id == project_id))
    if project_org_id is None or data_source_out_of_project_scope(
        data_source,
        project_id=project_id,
        project_organization_id=project_org_id,
        scanning_project_ids=scanning_project_ids,
    ):
        msg = (
            "This metric's data source belongs to another project and cannot be "
            "used here. Repoint the metric at a data source this project may use."
        )
        raise CollectionError(msg)


def _collect_sql(
    session: Session,
    *,
    definition: MetricDefinition,
    window: tuple[datetime, datetime] | None = None,
    manual_backfill: bool = False,
) -> dict[str, object]:
    """Execute a validated user SELECT per chunk and upsert bucketed float values.

    Floors timestamps to the interval (later rows overwrite earlier ones);
    ``NULL`` values leave the bucket absent while non-numeric cells error.
    Honours ``window`` (widening-only when ``manual_backfill=True``).
    """
    if definition.data_source_id is None or definition.interval is None:
        msg = "sql metric requires a data source and interval"
        raise CollectionError(msg)

    config = definition.config or {}
    metric_sql = config_str(config, "metric_sql")
    time_column = config_str(config, "time_column")
    if metric_sql is None or time_column is None:
        msg = "sql metric requires metric_sql and time_column in config"
        raise CollectionError(msg)
    value_column = config_str(config, "value_column") or SQL_VALUE_COLUMN

    try:
        safe_sql = validate_select_sql(
            metric_sql, value_column=value_column, time_column=time_column
        )
    except ValueError as exc:
        # Raise CollectionError so ``user_facing_error`` shows the validator's
        # message, which names the missing or unsafe part. A bare ValueError
        # becomes a generic internal error.
        raise CollectionError(str(exc)) from exc

    ds = session.get(DataSource, definition.data_source_id)
    if ds is None:
        msg = "DataSource for sql metric not found"
        raise CollectionError(msg)
    _reject_foreign_data_source(session, project_id=definition.project_id, data_source=ds)

    adapter = _build_adapter(ds)
    total_values = 0
    try:
        adapter.test_connection()
        interval_spec = get_interval(definition.interval)
        delta = interval_spec.delta
        time_from, time_to = _effective_value_window(
            session,
            metric_definition_id=definition.id,
            interval_code=interval_spec.code,
            window_override=window,
            manual_backfill=manual_backfill,
        )
        chunks = iter_window_chunks(
            time_from,
            time_to,
            interval_delta=delta,
            chunk_interval_code=definition.replay_chunk_interval,
        )
        for chunk_from, chunk_to in chunks:
            column_names, rows = adapter.get_preview_rows(
                safe_sql,
                limit=metric_query_fetch_limit(),
                time_column=time_column,
                time_from=chunk_from,
                time_to=chunk_to,
            )
            rows = reject_truncated_rows(
                rows,
                what="SQL metric query",
                chunk_from=chunk_from,
                chunk_to=chunk_to,
            )
            index_by_name = {name: i for i, name in enumerate(column_names)}
            if value_column not in index_by_name or time_column not in index_by_name:
                msg = f"sql metric must project {value_column!r} and {time_column!r} columns"
                raise CollectionError(msg)
            value_idx = index_by_name[value_column]
            time_idx = index_by_name[time_column]
            values: dict[datetime, float | None] = {}
            for row in rows:
                bucket = coerce_bucket(row[time_idx], interval_spec.code)
                cell = row[value_idx]
                values[bucket] = None if cell is None else coerce_value(cell)
            value_rows = _build_metric_value_rows(
                metric_definition_id=definition.id,
                scan_config_id=None,
                values=values,
            )
            delete_window(
                session,
                MetricValue,
                chunk_from,
                chunk_to,
                MetricValue.metric_definition_id == definition.id,
            )
            total_values += _upsert_metric_values_rows(session, rows=value_rows)
            # The last chunk commits with the success stamp, so a crash cannot leave
            # the whole window stored but not marked for scoring.
            if chunk_to != chunks[-1][1]:
                session.commit()
    finally:
        adapter.close()

    return {"values": total_values, "_collection_window_to": time_to}


def _open_probed_adapter(ds: DataSource) -> BaseAdapter:
    """Build ``ds``'s adapter and probe its connection; closed again if the probe fails."""
    adapter = _build_adapter(ds)
    try:
        adapter.test_connection()
    except BaseException:
        adapter.close()
        raise
    return adapter


def _compose_grid_region(
    session: Session,
    *,
    definition: MetricDefinition,
    composition: MetricComposition,
    scan_config: ScanConfig,
    delta: timedelta,
    numerator: Mapping[datetime, float],
    denominator: Mapping[datetime, float],
    user_id_column: str,
) -> tuple[int, bool]:
    """Evaluate and upsert one bounded region of one source grid.

    Returns ``(rows_written, evaluated)`` where ``evaluated`` is True even if
    every bucket divided by zero or was dropped. Both operands must already be
    cut to the region because the distinct-user query and delete span them.
    """
    if not numerator and not denominator:
        return 0, False

    if composition is MetricComposition.single:
        values = evaluate_composition(composition, numerator=numerator)
    elif composition is MetricComposition.ratio:
        values = evaluate_composition(
            composition,
            numerator=numerator,
            denominator=denominator,
        )
    else:
        if not numerator:  # pragma: no cover - per_distinct_user has no denominator series
            return 0, False
        # Bound the warehouse distinct-user query to the numerator range so its
        # densified union with the numerator can never exceed that range.
        if (
            scan_config.data_source_id is None
            or scan_config.time_column is None
            or scan_config.interval is None
        ):
            distinct: dict[datetime, float] = {}
        else:
            ds = session.get(DataSource, scan_config.data_source_id)
            if ds is None:
                msg = "DataSource for the composition source scan config not found"
                raise CollectionError(msg)
            distinct = collect_distinct_user_series(
                ds,
                scan_config=scan_config,
                user_id_column=user_id_column,
                time_from=min(numerator),
                time_to=max(numerator) + delta,
                connect=_open_probed_adapter,
            )
        values = evaluate_composition(composition, numerator=numerator, denominator=distinct)

    if not values:
        return 0, False
    # Derive the delete window from the union of all evaluated buckets (including
    # divide-by-zero None buckets), not numerator alone: a ratio denominator can
    # extend past numerator, and numerator-only deletes leave stale rows stranded
    # when the denominator later drops to zero.
    window_from = min(values)
    window_to = max(values) + delta

    value_rows = _build_metric_value_rows(
        metric_definition_id=definition.id,
        scan_config_id=scan_config.id,
        values=values,
    )
    delete_window(
        session,
        MetricValue,
        window_from,
        window_to,
        MetricValue.metric_definition_id == definition.id,
        MetricValue.scan_config_id == scan_config.id,
    )
    # ``True`` regardless: the window was processed and its watermark must move
    # even if every bucket the warehouse answered was non-finite and dropped.
    return _upsert_metric_values_rows(session, rows=value_rows), True


def _collect_event_composition(
    session: Session,
    *,
    definition: MetricDefinition,
    window: tuple[datetime, datetime] | None = None,
    manual_backfill: bool = False,
) -> dict[str, object]:
    """Compose an ``event_composition`` metric from stored ``event_metrics`` per grid.

    Runs at most two bounded regions per grid (forward resume and one backward
    backfill chunk) to stay under ``METRIC_QUERY_ROW_LIMIT``; already-composed
    middle buckets are not revisited. Ignores ``window`` and ``manual_backfill``.
    """
    binding_error = event_composition_binding_error(definition)
    if binding_error is not None:
        raise CollectionError(binding_error)
    raw_composition = definition.composition
    if raw_composition is None:  # pragma: no cover - the guard above already raised
        # Unreachable (already checked by ``event_composition_binding_error``);
        # kept so the type checker sees ``raw_composition`` narrowed.
        msg = "event_composition metric requires a composition"
        raise CollectionError(msg)
    composition = (
        raw_composition
        if isinstance(raw_composition, MetricComposition)
        else MetricComposition(raw_composition)
    )

    numerator_scope = _event_metric_scope(
        definition.numerator_event_id, definition.numerator_event_type_id
    )
    denominator_scope = (
        _event_metric_scope(definition.denominator_event_id, definition.denominator_event_type_id)
        if composition is MetricComposition.ratio
        else None
    )
    numerator_bounds = _event_metric_bounds_by_grid(session, numerator_scope)
    if not numerator_bounds:
        return {"values": 0, "grids": 0}
    denominator_bounds = (
        _event_metric_bounds_by_grid(session, denominator_scope)
        if denominator_scope is not None
        else {}
    )

    config = definition.config or {}
    user_id_column = config_str(config, "user_id_column") or DEFAULT_USER_ID_COLUMN
    stored_bounds_by_grid = _composition_stored_bounds_by_grid(
        session, metric_definition_id=definition.id
    )

    total_values = 0
    grids = 0
    for scan_config_id, bounds in numerator_bounds.items():
        scan_config = session.get(ScanConfig, scan_config_id)
        if scan_config is None or not scan_config.interval:
            # No interval: cannot align a delete window for this grid; skip.
            continue
        delta = get_interval(scan_config.interval).delta

        # Both operands together: a ratio is evaluated on the union of their buckets.
        oldest_buckets, newest_buckets = zip(
            bounds, denominator_bounds.get(scan_config_id, bounds), strict=True
        )
        head_bucket = max(newest_buckets)
        oldest_source = min(oldest_buckets)
        stored_bounds = stored_bounds_by_grid.get(scan_config_id)
        stored_min, stored_max = stored_bounds if stored_bounds is not None else (None, None)

        resume_floor = _composition_series_floor(
            stored_max=stored_max,
            head_bucket=head_bucket,
            delta=delta,
        )
        regions: list[tuple[datetime, datetime | None]] = [(resume_floor, None)]
        # One bounded step of the backward frontier, so a grid whose history is
        # longer than the first run's reach is filled in over successive runs
        # instead of being truncated for good.
        backfill = _composition_backfill_region(
            stored_min=stored_min,
            resume_floor=resume_floor,
            oldest_source=oldest_source,
            delta=delta,
        )
        if backfill is not None:
            regions.append(backfill)

        touched = False
        for floor, ceiling in regions:
            numerator, denominator = (
                _read_event_metric_series(
                    session, scope, scan_config_id=scan_config_id, floor=floor, ceiling=ceiling
                )
                if scope is not None
                else {}
                for scope in (numerator_scope, denominator_scope)
            )
            rows_written, evaluated = _compose_grid_region(
                session,
                definition=definition,
                composition=composition,
                scan_config=scan_config,
                delta=delta,
                numerator=numerator,
                denominator=denominator,
                user_id_column=user_id_column,
            )
            total_values += rows_written
            touched = touched or evaluated
        if touched:
            grids += 1

    session.commit()
    return {"values": total_values, "grids": grids}


@worker_task(COLLECT_METRIC_DEFINITIONS, bind=True)
def collect_metric_definitions(
    self: object,
    metric_definition_id: str,
    window_from: str | None = None,
    window_to: str | None = None,
    force: bool = False,
    manual_backfill: bool = False,
) -> dict[str, object]:
    """Collect one ``sql`` or ``event_composition`` metric into ``metric_values``.

    Fact metrics use ``collect_fact_metrics_batch``. ``force=True`` also collects non-active
    metrics; the scheduler must leave it False. ``event_composition`` ignores the ISO window.
    With ``manual_backfill=True`` the window never starts later than the metric's resume point.
    """
    session = _get_sync_session()
    try:
        return execute_collect_metric_definition(
            session,
            metric_definition_id,
            window=_parse_window_override(window_from, window_to),
            force=force,
            manual_backfill=manual_backfill,
        )
    finally:
        session.close()


def execute_collect_metric_definition(
    session: Session,
    metric_definition_id: str,
    *,
    window: tuple[datetime, datetime] | None = None,
    force: bool = False,
    manual_backfill: bool = False,
    dispatch_alerts: bool = True,
) -> dict[str, object]:
    """The body of :func:`collect_metric_definitions`, on a session the caller owns.

    Split out so demo provisioning collects its catalog metrics with the
    worker's own collectors on the session it seeds with; the task wraps it with
    the worker's session and parses the window strings.
    """
    definition: MetricDefinition | None = None
    try:
        definition = session.get(MetricDefinition, uuid.UUID(metric_definition_id))
        if definition is None:
            msg = f"MetricDefinition {metric_definition_id} not found"
            raise ValueError(msg)

        if not force and definition.status != MetricStatus.active:
            logger.info(
                "MetricDefinition %s is %s, not active; skipping",
                metric_definition_id,
                definition.status,
            )
            _release_skipped_metrics(session, [definition])
            return {"skipped": True, "metric_definition_id": metric_definition_id}

        kind = (
            definition.kind
            if isinstance(definition.kind, MetricKind)
            else MetricKind(definition.kind)
        )
        project_id = definition.project_id
        metric_id = definition.id
        if kind is MetricKind.sql:
            if dispatch_alerts:
                _finish_pending_scoring(session, MetricDefinition.id == metric_id)
            summary = _collect_sql(
                session, definition=definition, window=window, manual_backfill=manual_backfill
            )
        elif kind is MetricKind.event_composition:
            summary = _collect_event_composition(
                session, definition=definition, window=window, manual_backfill=manual_backfill
            )
        else:
            # A fact metric dispatched here instead of to ``collect_fact_metrics_batch``.
            msg = f"Metric collection is not implemented for kind {kind.value!r}"
            raise NotImplementedError(msg)
        raw_window_to = summary.pop("_collection_window_to", None)
        collection_window_to = raw_window_to if isinstance(raw_window_to, datetime) else None
        _stamp_metric_success(
            session,
            definition,
            collected_at=datetime.now(UTC),
            window_to=collection_window_to,
            mark_scoring_pending=dispatch_alerts,
        )
    except Exception as exc:
        logger.exception("Metric collection failed for %s", metric_definition_id)
        if definition is not None:
            _stamp_metric_error(session, definition, exc)
        else:
            session.rollback()
        raise

    # Outside the handler above: a time limit hit while scoring must not mark a
    # committed collection as failed. ``event_composition`` scoring belongs to its scan.
    if kind is not MetricKind.event_composition:
        _score_and_alert(session, project_id, [metric_id], dispatch_alerts=dispatch_alerts)
    return {"metric_definition_id": metric_definition_id, "kind": kind.value, **summary}


def _metric_kind(definition: MetricDefinition) -> MetricKind:
    """Coerce a definition's stored kind to the ``MetricKind`` enum."""
    if isinstance(definition.kind, MetricKind):
        return definition.kind
    return MetricKind(definition.kind)


def _run_fact_metrics_batch(
    session: Session,
    *,
    definitions: list[MetricDefinition],
    window_override: tuple[datetime, datetime] | None = None,
    manual_backfill_all: bool = False,
    completion_metric_id: uuid.UUID | None = None,
    dispatch_alerts: bool = True,
) -> dict[str, int]:
    """Group fact metrics by interval and collect each group in shared scans.

    Runs the completion metric's group and metric last. Forwards ``window_override``
    for explicit callers, or computes a per-interval manual window when
    ``manual_backfill_all=True`` so dependent intervals stay on their own grid.
    """
    if dispatch_alerts:
        _finish_pending_scoring(
            session, MetricDefinition.id.in_([definition.id for definition in definitions])
        )
    totals = {"metrics": 0, "collected": 0, "errors": 0, "values": 0, "breakdown_values": 0}
    by_interval: dict[str, list[MetricDefinition]] = {}
    for definition in definitions:
        if definition.interval is None:
            totals["metrics"] += 1
            totals["errors"] += 1
            _stamp_metric_error(
                session, definition, CollectionError("fact metric requires an interval")
            )
            continue
        by_interval.setdefault(str(definition.interval), []).append(definition)

    completion_interval = next(
        (
            str(definition.interval)
            for definition in definitions
            if definition.id == completion_metric_id and definition.interval is not None
        ),
        None,
    )
    ordered_groups = sorted(
        by_interval.items(),
        key=lambda item: (item[0] == completion_interval, item[0]),
    )
    for interval_code, raw_group in ordered_groups:
        group = sorted(
            raw_group,
            key=lambda definition: (
                definition.id == completion_metric_id,
                str(definition.id),
            ),
        )
        group_window = (
            compute_manual_collect_window(interval_code) if manual_backfill_all else window_override
        )
        group_totals = _run_fact_interval_group(
            session,
            definitions=group,
            interval_spec=get_interval(interval_code),
            window_override=group_window,
            manual_backfill=manual_backfill_all,
            completion_metric_id=(
                completion_metric_id if interval_code == completion_interval else None
            ),
            prior_errors=totals["errors"],
            dispatch_alerts=dispatch_alerts,
        )
        for key, value in group_totals.items():
            totals[key] += value
    return totals


@worker_task(COLLECT_FACT_METRICS_BATCH, bind=True)
def collect_fact_metrics_batch(
    self: object,
    metric_ids: list[str],
    window_from: str | None = None,
    window_to: str | None = None,
    force: bool = False,
    manual_backfill_all: bool = False,
    completion_metric_id: str | None = None,
) -> dict[str, int]:
    """Collect a batch of fact metrics, sharing one warehouse scan per fact table.

    Filters to active ``fact`` metrics (plus draft/archived if ``force=True``),
    clears ``running`` markers on skipped ones, and stamps unfinished metrics on
    batch abort. Supports ISO window overrides and per-interval ``manual_backfill_all``.
    """
    requested = [uuid.UUID(metric_id) for metric_id in metric_ids]
    session = _get_sync_session()
    try:
        window = _parse_window_override(window_from, window_to)
        loaded = (
            session.execute(select(MetricDefinition).where(MetricDefinition.id.in_(requested)))
            .scalars()
            .all()
        )
        definitions = sorted(
            (
                definition
                for definition in loaded
                if (force or definition.status == MetricStatus.active)
                and _metric_kind(definition) is MetricKind.fact
            ),
            key=lambda definition: str(definition.id),
        )
        _release_skipped_metrics(
            session, [definition for definition in loaded if definition not in definitions]
        )
        if not definitions:
            return {"metrics": 0, "collected": 0, "errors": 0, "values": 0, "breakdown_values": 0}
        return _run_fact_metrics_batch(
            session,
            definitions=definitions,
            window_override=window,
            manual_backfill_all=manual_backfill_all,
            completion_metric_id=(
                uuid.UUID(completion_metric_id) if completion_metric_id is not None else None
            ),
        )
    except Exception as exc:
        logger.exception("Batch fact metric collection failed for %s", metric_ids)
        _stamp_unfinished_metrics(session, requested, exc)
        raise
    finally:
        session.close()
