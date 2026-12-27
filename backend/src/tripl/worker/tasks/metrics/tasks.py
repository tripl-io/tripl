"""Worker task definition for metrics collection.

``collect_metrics`` runs the phases in sibling modules: ``catalog_sync`` (Phase 1,
event catalog sync) and ``chunk_processing`` (Phase 2, warehouse query and upserts
per chunk). ``schedule.check_metrics_due`` dispatches it. The task name comes from
``COLLECT_METRICS`` in ``tripl.jobs.catalog``: keep it stable, queued jobs carry it.

``execute_collect_metrics`` passes one ``_CollectionRun`` through preparation,
catalog sync, chunk collection, detection/dispatch, and summary.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, cast

from sqlalchemy import func as sa_func
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from tripl import cache, realtime
from tripl.core.adapters.base import BaseAdapter, ColumnInfo, rank_top_n_once
from tripl.core.analyzers._json_object_properties import is_object_property
from tripl.core.analyzers.cardinality import _is_json_type
from tripl.core.bucketing import to_utc
from tripl.core.collection_progress import collection_progress_to
from tripl.core.collection_schedule import (
    METRICS_COLLECTION_MODE,
    RECENT_JOB_SCAN_LIMIT,
    is_dispatcher_collection_job,
)
from tripl.core.errors import CollectionError
from tripl.core.intervals import IntervalSpec, get_interval
from tripl.core.json_string_columns import scan_source_query
from tripl.core.metrics.windows import (
    ceil_to_interval,
    floor_to_interval,
    iter_window_chunks,
    parse_task_datetime,
)
from tripl.core.plan_scope import main_branch_id
from tripl.core.scan_naming import scan_group_column
from tripl.jobs.catalog import COLLECT_METRICS
from tripl.models.data_source import DataSource, DBType
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.models.variable import Variable
from tripl.models.variable_value import VariableValue
from tripl.services.alerting.send_queue import queue_delivery
from tripl.services.events.shadow_identity import resolve_held_candidates
from tripl.services.scans.source_freshness import (
    compute_config_freshness,
    is_holding,
    load_settling_delay,
)
from tripl.services.settings import app_settings_service
from tripl.worker.registry import worker_task
from tripl.worker.search_reindex import reindex_main_branch_from_worker
from tripl.worker.tasks._errors import user_facing_error
from tripl.worker.tasks.metrics._helpers import (
    _build_adapter,
    _get_sync_session,
)
from tripl.worker.tasks.metrics.attribution import recompute_anomaly_attributions
from tripl.worker.tasks.metrics.catalog_sync import CatalogSyncResult, sync_catalog
from tripl.worker.tasks.metrics.chunk_processing import ChunkStats, process_chunk
from tripl.worker.tasks.metrics.coverage import covered_buckets_from_scan_jobs
from tripl.worker.tasks.metrics.demo_window import (
    clamp_demo_window_end,
    clamp_demo_window_start,
)
from tripl.worker.tasks.metrics.detect import (
    ANOMALY_TRAILING_REEVAL_BUCKETS,
    NO_INGESTION_SETTLING,
    _recalculate_metric_anomalies,
    _recalculate_metric_breakdown_anomalies,
    coverage_history_start,
)
from tripl.worker.tasks.metrics.dispatch import _prepare_alert_deliveries
from tripl.worker.tasks.metrics.freshness import (
    live_judgement_clock,
    record_collection_freshness,
)
from tripl.worker.tasks.metrics.generation import (
    _accumulate_replay_json_samples_from_events,
    _augment_json_value_paths_for_replay_tokens,
    _merge_replay_variable_samples,
)
from tripl.worker.tasks.metrics.metric_rows import _get_scan_json_value_path_map
from tripl.worker.tasks.metrics.regression import _recalculate_release_regressions
from tripl.worker.tasks.metrics.release_annotations import _sync_release_annotations
from tripl.worker.tasks.metrics.shared_breakdown import (
    PrefetchedBreakdownAdapter,
    TickRows,
    prefetch_tick_rows,
)
from tripl.worker.tasks.metrics.signals import (
    _get_visible_signal_scope_keys,
)
from tripl.worker.tasks.notification_producers import produce_notifications
from tripl.worker.utils.job_status import (
    TERMINAL_SCAN_JOB_STATUSES,
    closed_by_someone_else,
)
from tripl.worker.utils.query_windows import TimeWindow, resolve_lookback_window
from tripl.worker.utils.reserved_columns import reserved_catalog_columns
from tripl.worker.utils.scan_preset import preset_scan_columns
from tripl.worker.variable_sweep import retire_unused_variables, retired_details_line

logger = logging.getLogger(__name__)

# (variable, event, field): the key of a variable's stored observations.
_ContextKey = tuple[uuid.UUID, uuid.UUID, uuid.UUID]

METRICS_REPLAY_MODE = "metrics_replay"

# How far back a scheduled collection reaches when the config has never been
# collected: enough history for the detector to have a baseline on the first run.
SCHEDULED_BACKFILL_BUCKETS = 30

# How much of the already-collected grid a scheduled run re-reads. Warehouses
# keep delivering rows for a bucket after it closes (see
# ``source_freshness.DEFAULT_SETTLING``), so the newest stored bucket is
# re-collected rather than trusted. Two buckets back from the exclusive progress
# end covers the newest collected bucket and the one before it.
SCHEDULED_RESUME_OVERLAP_BUCKETS = 2


def _last_collected_window_to(session: Session, scan_config_id: uuid.UUID) -> datetime | None:
    """Return ``result_summary["time_to"]`` of the newest completed collection job.

    Counts manual and scheduled ``metrics_collection`` jobs only (never replays
    or scans) so empty windows advance progress instead of re-dispatching every
    tick. May sit off the current interval grid; floor before using as a bound.
    """
    summaries = session.execute(
        select(ScanJob.result_summary)
        .where(
            ScanJob.scan_config_id == scan_config_id,
            ScanJob.status == ScanJobStatus.completed.value,
        )
        .order_by(ScanJob.created_at.desc())
        .limit(RECENT_JOB_SCAN_LIMIT)
    ).scalars()
    for summary in summaries:
        if summary is None or not is_dispatcher_collection_job(summary):
            continue
        raw_to = summary.get("time_to")
        if not isinstance(raw_to, str):
            continue
        try:
            return parse_task_datetime(raw_to)
        except ValueError:
            continue
    return None


def main_plan_event_types_by_name(session: Session, project_id: uuid.UUID) -> dict[str, EventType]:
    """Return main-branch ``EventType``s keyed by name for grouped collection.

    Branch-scoping is required because working branches deep-copy event types
    under the same names; an unscoped dict lets branch copies shadow main series
    or double-count buckets.
    """
    plan_branch = main_branch_id(session, project_id)
    rows = (
        session.execute(
            select(EventType).where(
                EventType.project_id == project_id,
                EventType.branch_id == plan_branch,
            )
        )
        .scalars()
        .all()
    )
    return {et.name: et for et in rows}


def _build_replay_progress_summary(
    *,
    time_from_dt: datetime,
    time_to_dt: datetime,
    replay_chunk_interval: str | None,
    total_chunks: int,
    completed_chunks: int,
    phase: str,
    current_chunk_index: int | None = None,
    current_chunk: tuple[datetime, datetime] | None = None,
) -> dict[str, object]:
    safe_total = max(total_chunks, 0)
    safe_completed = min(max(completed_chunks, 0), safe_total)
    return {
        "mode": METRICS_REPLAY_MODE,
        "time_from": time_from_dt.isoformat(),
        "time_to": time_to_dt.isoformat(),
        "catalog_sync_skipped": True,
        "replay_chunk_interval": replay_chunk_interval or "whole-window",
        "replay_chunks_total": safe_total,
        "replay_chunks_completed": safe_completed,
        "replay_progress_percent": round((safe_completed / safe_total) * 100, 1)
        if safe_total
        else 100.0,
        "replay_progress_phase": phase,
        "replay_current_chunk_index": current_chunk_index,
        "replay_current_chunk_from": current_chunk[0].isoformat() if current_chunk else None,
        "replay_current_chunk_to": current_chunk[1].isoformat() if current_chunk else None,
    }


def _replay_position(
    time_from: datetime, time_to: datetime, chunks: list[TimeWindow]
) -> dict[str, object]:
    """What must be unchanged for a replay to continue instead of starting over."""
    return {
        "time_from": time_from.isoformat(),
        "time_to": time_to.isoformat(),
        "chunks": len(chunks),
        "counters": sorted(item.name for item in fields(ChunkStats)),
    }


def _save_replay_cursor(run: _CollectionRun, *, completed_chunks: int) -> None:
    """Record the chunks done and what they counted, for the worker that may take over.

    Only while the job runs: a cancel between two chunks has cleared the cursor.
    """
    cursor = {
        "position": _replay_position(run.time_from, run.time_to, run.chunks),
        "completed_chunks": completed_chunks,
        "totals": {
            item.name: sorted(value) if isinstance(value, set) else value
            for item in fields(run.totals)
            for value in (getattr(run.totals, item.name),)
        },
        "values_touched": [[str(part) for part in key] for key in run.replay_values_touched],
    }
    run.session.execute(
        update(ScanJob)
        .where(ScanJob.id == run.job.id, ScanJob.status == ScanJobStatus.running.value)
        .values(replay_cursor=cursor)
        .execution_options(synchronize_session=False)
    )


def _load_replay_cursor(run: _CollectionRun) -> None:
    """Continue after the chunks an earlier claim of this job finished, with their totals.

    Without a cursor for this very window the replay starts over: chunks skipped
    without their totals would be missing from the run report.
    """
    cursor = run.session.scalar(select(ScanJob.replay_cursor).where(ScanJob.id == run.job.id))
    if cursor is None or cursor["position"] != _replay_position(
        run.time_from, run.time_to, run.chunks
    ):
        return
    for name, value in cursor["totals"].items():
        setattr(run.totals, name, type(getattr(run.totals, name))(value))
    run.replay_values_touched = {
        (uuid.UUID(variable_id), uuid.UUID(event_id), uuid.UUID(field_id))
        for variable_id, event_id, field_id in cursor["values_touched"]
    }
    run.resumed_chunks = cursor["completed_chunks"]


def _latest_complete_boundary(delta: timedelta) -> datetime:
    """Where the interval still filling now starts, in UTC."""
    return to_utc(floor_to_interval(datetime.now(UTC), delta))


def _resolve_collection_window(
    session: Session,
    *,
    config: ScanConfig,
    delta: timedelta,
    manual_time_from: str | None,
    manual_time_to: str | None,
) -> tuple[datetime, datetime, bool]:
    """Resolve tz-aware UTC ``(time_from, time_to, is_replay)`` for one collection.

    Normalizes every source to aware UTC (stored buckets are aware on PostgreSQL
    and naive on SQLite) so comparisons with ``covered_buckets`` and evaluation
    bounds stay homogeneous.
    """
    if (manual_time_from is None) != (manual_time_to is None):
        msg = "Both time_from and time_to are required for metrics replay"
        raise ValueError(msg)

    time_to = _latest_complete_boundary(delta)
    if manual_time_from is not None and manual_time_to is not None:
        requested_from = parse_task_datetime(manual_time_from)
        requested_to = parse_task_datetime(manual_time_to)
        if requested_from >= requested_to:
            msg = "time_from must be earlier than time_to"
            raise ValueError(msg)

        effective_from = to_utc(floor_to_interval(requested_from, delta))
        effective_to = to_utc(ceil_to_interval(requested_to, delta))
        if effective_to > time_to:
            # Raise CollectionError so this user-facing refusal survives
            # user_facing_error on the run report (worker guard beside the API check).
            msg = (
                f"the replay end {requested_to:%Y-%m-%d %H:%M} UTC falls inside the current "
                f"{config.interval} interval, which is still filling. Choose an end at or "
                f"before {time_to:%Y-%m-%d %H:%M} UTC."
            )
            raise CollectionError(msg)
        if effective_from >= effective_to:
            # Unreachable in production: ``requested_from < requested_to`` is
            # checked above and ``floor(x) <= x <= ceil(x)``, so the floored start
            # is always below the ceiled end. Kept as a guard, and curated for the
            # same reason as the branch above.
            msg = "the replay period does not contain a single complete interval."
            raise CollectionError(msg)
        return effective_from, effective_to, True

    last_bucket = session.execute(
        select(sa_func.max(EventMetric.bucket)).where(
            EventMetric.scan_config_id == config.id,
        )
    ).scalar()
    # Resume from ``collection_progress_to`` (later of newest stored bucket and
    # last completed job watermark), matching the dispatcher and catalog-metric
    # collector, so silent sources do not widen their window without bound.
    progress_to = collection_progress_to(
        last_bucket=last_bucket,
        watermark=_last_collected_window_to(session, config.id),
        delta=delta,
    )
    if progress_to is None:
        time_from = time_to - delta * SCHEDULED_BACKFILL_BUCKETS
    else:
        # Clamp with ``min`` so source clock skew cannot invert the window.
        # Floor onto the current grid: watermarks from older origins or edited
        # intervals can sit off-grid, causing GROUP BY to emit a leading bucket
        # below ``time_from`` that misses the delete pass and overwrites a full
        # bucket with a partial tail. Flooring only moves the start earlier.
        resume_from = to_utc(floor_to_interval(min(progress_to, time_to), delta))
        time_from = resume_from - delta * SCHEDULED_RESUME_OVERLAP_BUCKETS
    return time_from, time_to, False


def _resolve_held_shadow_candidates(session: Session, config: ScanConfig) -> int:
    """Best-effort: resolve this config's candidates an event now holds.

    In its own SAVEPOINT, like the attribution pass: inbox housekeeping must
    never fail the collection it rides on.
    """
    try:
        with session.begin_nested():
            return resolve_held_candidates(session, config.id)
    except Exception:
        logger.exception("shadow candidate resolution failed: scan=%s", config.id)
        return 0


def _recompute_attributions(
    session: Session,
    config: ScanConfig,
    *,
    evaluation_start: datetime,
    evaluation_end: datetime,
) -> int:
    """Best-effort attribution pass in its own SAVEPOINT.

    Any failure logs and rolls back only the attributions so anomalies stay
    intact (reading ``not_computed`` until the next run).
    """
    try:
        with session.begin_nested():
            return recompute_anomaly_attributions(
                session,
                config,
                evaluation_start=evaluation_start,
                evaluation_end=evaluation_end,
            )
    except Exception:
        logger.exception("anomaly attribution failed: scan=%s", config.id)
        return 0


def _widen_for_held_buckets(
    session: Session,
    config: ScanConfig,
    *,
    delta: timedelta,
    time_from: datetime,
    time_to: datetime,
) -> datetime:
    """Widen a scheduled run's start over buckets a late or overdue source left empty.

    The progress watermark advances while the source is late, so without this the
    first run after recovery scores the unread buckets as drops. Starts at
    ``floor(last_event_at) + delta``, at most ``SCHEDULED_BACKFILL_BUCKETS`` before
    ``time_to``, and never narrows the window. Call it before
    ``record_collection_freshness``, which overwrites the ``last_event_at`` read here.
    """
    previous_event_at = config.last_event_at
    if previous_event_at is None:
        return time_from
    previous = compute_config_freshness(session, config, config.project_id, datetime.now(UTC))
    if not is_holding(previous):
        return time_from
    first_missing = to_utc(floor_to_interval(to_utc(previous_event_at), delta)) + delta
    cap = to_utc(time_to) - delta * SCHEDULED_BACKFILL_BUCKETS
    widened = max(first_missing, cap)
    if widened >= to_utc(time_from):
        return time_from
    # Hand the window back in the awareness it arrived in (naive on SQLite).
    return widened if time_from.tzinfo is not None else widened.replace(tzinfo=None)


@worker_task(COLLECT_METRICS, bind=True)
def collect_metrics(
    self: object,
    scan_config_id: str,
    job_id: str | None = None,
    time_from: str | None = None,
    time_to: str | None = None,
) -> dict[str, object]:
    """Collect time-bucketed event counts from the warehouse into ``event_metrics``.

    Phase 1 syncs events via the scan pipeline; Phase 2 queries time-bucketed
    counts, matches rows to events, and upserts metrics.
    """
    session = _get_sync_session()
    try:
        return execute_collect_metrics(
            session,
            scan_config_id,
            job_id,
            time_from,
            time_to,
            task_id=getattr(getattr(self, "request", None), "id", None),
        )
    finally:
        session.close()


@dataclass
class _CollectionRun:
    """One collection: what it resolved up front, then what its phases added to it."""

    session: Session
    config: ScanConfig
    job: ScanJob
    adapter: BaseAdapter
    visible_signals_before: set[tuple[str, str]]
    columns: list[ColumnInfo]
    regular_cols: list[str]
    json_cols: list[str]
    json_value_path_map: dict[str, list[str]]
    scan_row_limit: int
    metrics_row_limit: int
    interval: IntervalSpec
    window_opened_at: datetime
    time_from: datetime
    time_to: datetime
    is_replay: bool
    chunks: list[TimeWindow]
    catalog_window: TimeWindow
    # Whether the operator chose ``catalog_window`` or it is the collection window.
    catalog_window_declared: bool
    # Chunks an earlier claim of this very job finished; only a replay resumes.
    resumed_chunks: int = 0
    # The one chunk's rows when the catalog's breakdown is folded from them too.
    tick_rows: TickRows | None = None

    catalog: CatalogSyncResult = field(default_factory=CatalogSyncResult)
    # ``None`` means the run did not sweep; 0 that it swept and found nothing.
    variables_retired: int | None = None
    totals: ChunkStats = field(default_factory=ChunkStats)
    replay_samples: dict[_ContextKey, dict[str, object]] = field(default_factory=dict)
    stored_sample_sizes: dict[_ContextKey, int] = field(default_factory=dict)
    replay_values_touched: set[_ContextKey] = field(default_factory=set)


@dataclass
class _DetectionOutcome:
    """What scoring the collected window found and queued."""

    freshness_status: str
    anomalies: int = 0
    breakdown_anomalies: int = 0
    release_regressions: int = 0
    release_annotations: int = 0
    attributions: int = 0
    signals_added: int = 0
    signals_removed: int = 0
    # Appended to by the detector and the dispatcher, one entry per call.
    held_counts: list[int] = field(default_factory=list)
    buffered_counts: list[int] = field(default_factory=list)
    delivery_ids: list[uuid.UUID] = field(default_factory=list)


def _heartbeat_replay_progress(
    run: _CollectionRun,
    *,
    phase: str,
    completed_chunks: int,
    current_chunk_index: int | None = None,
) -> None:
    run.job.updated_at = datetime.now(UTC)
    run.job.result_summary = _build_replay_progress_summary(
        time_from_dt=run.time_from,
        time_to_dt=run.time_to,
        replay_chunk_interval=run.config.replay_chunk_interval,
        total_chunks=len(run.chunks),
        completed_chunks=completed_chunks,
        phase=phase,
        current_chunk_index=current_chunk_index,
        current_chunk=run.chunks[current_chunk_index - 1] if current_chunk_index else None,
    )
    run.session.commit()


def _refuse_closed_job(job: ScanJob) -> dict[str, object] | None:
    """Skip a task whose job reached a terminal state while queued.

    Prevents redoing cancelled, reaped, or completed jobs; ``running`` is not
    terminal because dispatch creates ``pending`` jobs (so ``running`` is a
    re-claim after a lost lease).
    """
    if job.status not in TERMINAL_SCAN_JOB_STATUSES:
        return None
    if job.status == ScanJobStatus.cancelled.value:
        logger.info("collect_metrics %s was cancelled before start; skipping", job.id)
        return {"cancelled": True}
    logger.warning("collect_metrics %s is already %s before start; skipping", job.id, job.status)
    return {"skipped": True, "job_status": job.status}


def _start_job(
    session: Session, config: ScanConfig, job: ScanJob | None, *, task_id: str | None
) -> ScanJob:
    if job is None:
        job = ScanJob(id=uuid.uuid4(), scan_config_id=config.id)
        session.add(job)
    job.status = ScanJobStatus.running.value
    job.started_at = job.started_at or datetime.now(UTC)
    job.completed_at = None
    job.error_message = None
    job.celery_task_id = task_id
    session.commit()
    return job


def _prepare_run(
    session: Session,
    config: ScanConfig,
    job: ScanJob,
    adapter: BaseAdapter,
    *,
    is_demo_source: bool,
    is_reclaimed: bool,
    visible_signals_before: set[tuple[str, str]],
    manual_time_from: str | None,
    manual_time_to: str | None,
) -> _CollectionRun:
    """Resolve the columns, limits, window and chunks everything after reads."""
    assert config.interval is not None
    columns = [
        column
        for column in adapter.get_columns(scan_source_query(adapter, config))
        if column.name != config.time_column
    ]
    # The "event + properties" preset reads only the columns it needs.
    columns = preset_scan_columns(config, columns)
    logger.info(f"Found {len(columns)} columns in base query")

    # The project's organization's row-limit defaults, clamped to the
    # operator's ceiling.
    runtime_config = app_settings_service.get_runtime_config_sync(
        session, org_id=app_settings_service.project_org_id_sync(session, config.project_id)
    )

    interval = get_interval(config.interval)
    # Freshness is judged as of this read, not after the warehouse read
    # (``live_judgement_clock``): a run that straddles a bucket boundary
    # must not read a bucket it never collected as late data.
    window_opened_at = datetime.now(UTC)
    time_from, time_to, is_replay = _resolve_collection_window(
        session,
        config=config,
        delta=interval.delta,
        manual_time_from=manual_time_from,
        manual_time_to=manual_time_to,
    )
    if not is_replay:
        time_from = _widen_for_held_buckets(
            session, config, delta=interval.delta, time_from=time_from, time_to=time_to
        )
    if is_demo_source:
        # A demo source reads the shared demo warehouse, which forgets hours
        # past its retention: a window reaching further back (a resume after
        # a long pause, a deep replay) would store those hours as zeros.
        time_from = clamp_demo_window_start(
            time_from, time_to, interval_code=config.interval, now=datetime.now(UTC)
        )
        # ...and the writer may not have finished the newest hour yet.
        time_to = clamp_demo_window_end(time_from, time_to, interval_code=config.interval)

    chunks = iter_window_chunks(
        time_from,
        time_to,
        interval_delta=interval.delta,
        chunk_interval_code=config.replay_chunk_interval,
    )
    declared_window = resolve_lookback_window(
        time_column=config.time_column,
        lookback_hours=config.scan_lookback_hours,
        end=time_to,
    )
    run = _CollectionRun(
        session=session,
        config=config,
        job=job,
        adapter=adapter,
        visible_signals_before=visible_signals_before,
        columns=columns,
        regular_cols=[c.name for c in columns if not _is_json_type(c.type_name)],
        json_cols=[c.name for c in columns if _is_json_type(c.type_name)],
        json_value_path_map=_get_scan_json_value_path_map(config),
        scan_row_limit=config.scan_row_limit or runtime_config.scan_row_limit_default,
        metrics_row_limit=config.metrics_row_limit or runtime_config.metrics_row_limit_default,
        interval=interval,
        window_opened_at=window_opened_at,
        time_from=time_from,
        time_to=time_to,
        is_replay=is_replay,
        chunks=chunks,
        catalog_window=declared_window or (time_from, time_to),
        catalog_window_declared=declared_window is not None,
    )
    if is_replay and is_reclaimed:
        _load_replay_cursor(run)
    if run.resumed_chunks:
        logger.info(
            "Resuming metrics replay for %s after %s/%s completed chunks",
            config.id,
            run.resumed_chunks,
            len(chunks),
        )
    if is_replay:
        _heartbeat_replay_progress(run, phase="preparing", completed_chunks=run.resumed_chunks)
    return run


def _catalog_adapter(run: _CollectionRun) -> Any:
    """The adapter the catalog sync reads, over the tick's own rows when it can be.

    When the catalog window IS the one collection chunk (every config without a
    declared ``scan_lookback_hours``), the catalog's breakdown is that chunk's
    bucketed rows summed over the bucket, so one warehouse read serves both.
    """
    config = run.config
    if run.is_replay or len(run.chunks) != 1 or run.catalog_window != run.chunks[0]:
        return run.adapter
    assert config.time_column is not None
    time_from, time_to = run.chunks[0]
    run.tick_rows = prefetch_tick_rows(
        run.adapter,
        base_query=scan_source_query(run.adapter, config),
        time_column=config.time_column,
        interval_code=run.interval.code,
        regular_columns=run.regular_cols,
        json_columns=run.json_cols,
        json_value_paths=run.json_value_path_map,
        time_from=time_from,
        time_to=time_to,
        metrics_row_limit=run.metrics_row_limit,
    )
    # A truncated read cannot stand in for the catalog's breakdown: the catalog
    # queries for itself, and the chunk raises its row-limit error on these rows.
    if len(run.tick_rows.rows) > run.metrics_row_limit:
        return run.adapter
    return PrefetchedBreakdownAdapter(run.adapter, run.tick_rows)


def _sync_run_catalog(run: _CollectionRun) -> None:
    """Phase 1: the scan pipeline's catalog sync, or the stored catalog on a replay."""
    session, config = run.session, run.config
    run.catalog = sync_catalog(
        session,
        adapter=_catalog_adapter(run),
        config=config,
        columns=run.columns,
        skip_cols=reserved_catalog_columns(config),
        json_value_path_map=run.json_value_path_map,
        scan_row_limit=run.scan_row_limit,
        metrics_row_limit=run.metrics_row_limit,
        time_from_dt=run.time_from,
        time_to_dt=run.time_to,
        catalog_scan_window=run.catalog_window,
        is_replay=run.is_replay,
        # Only a view the operator declared may replace the per-field value
        # distributions a manual scan wrote; the collection window would make
        # the event page's "Seen with N values" line come and go per tick.
        record_field_observations=run.catalog_window_declared,
    )
    if not run.is_replay:
        # A catalog sync can just have created the event a shadow candidate
        # was waiting for (an unplanned name it auto-adds): resolve those
        # candidates now, so the inbox stops offering them.
        _resolve_held_shadow_candidates(session, config)
    session.commit()


def _sweep_unused_variables(run: _CollectionRun) -> None:
    """Retire variables left unreferenced by catalog sync and reindex the main branch.

    Skipped on replay. Runs after commit so reindex sees retirements and later
    failures cannot roll them back. Without a declared ``scan_lookback_hours``,
    scalar-derived variables are left alone to avoid narrow-window flips.
    """
    if run.is_replay:
        return
    session, config, job = run.session, run.config, run.job
    run.variables_retired = retire_unused_variables(
        session,
        project_id=config.project_id,
        branch_id=main_branch_id(session, config.project_id),
        include_scalar_derived=run.catalog_window_declared,
    )
    if run.variables_retired:
        # Stamped as soon as the delete is durable: everything after this can
        # raise, and a failed run must still say what it destroyed. No window in
        # the stub, so it cannot claim coverage. A new dict, because a JSON
        # column does not see an in-place mutation.
        stub = dict(job.result_summary) if isinstance(job.result_summary, dict) else {}
        stub.setdefault("mode", METRICS_COLLECTION_MODE)
        stub["variables_retired"] = run.variables_retired
        stub["details"] = [retired_details_line(run.variables_retired)]
        job.result_summary = stub
        session.commit()
    reindex_main_branch_from_worker(session, config.project_id)


def _sample_replay_json_paths(run: _CollectionRun) -> None:
    """Widen the JSON paths to those the replayed events use, and sample them."""
    catalog, config = run.catalog, run.config
    if not (run.is_replay and catalog.replay_events and run.json_cols):
        return
    run.json_value_path_map = _augment_json_value_paths_for_replay_tokens(
        json_value_path_map=run.json_value_path_map,
        json_columns=run.json_cols,
        replay_events=catalog.replay_events,
        variable_index=catalog.replay_variables_by_token,
    )
    if not catalog.replay_variables_by_token or not hasattr(run.adapter, "get_json_path_samples"):
        return
    wants_objects = any(
        is_object_property(variable) for variable in catalog.replay_variables_by_token.variables()
    )
    _accumulate_replay_json_samples_from_events(
        run.replay_samples,
        events=catalog.replay_events,
        json_path_samples=run.adapter.get_json_path_samples(
            scan_source_query(run.adapter, config),
            run.json_cols,
            time_column=config.time_column,
            time_from=run.time_from,
            time_to=run.time_to,
            path_limit=2000,
            sample_limit=20,
            sample_row_limit=5000,
            # Whole objects only when an object property wants them, so a
            # sampler that does not know them is not handed the argument.
            **({"include_objects": True} if wants_objects else {}),
        ),
        variable_index=catalog.replay_variables_by_token,
    )


def _store_replay_samples(run: _CollectionRun) -> None:
    """Merge the samples that grew since the last chunk into the stored contexts.

    ``replay_samples`` keeps every value of the run and every stored value the
    merge cut, so a full high-cardinality context still counts what its stored
    sample cannot show.
    """
    run.replay_values_touched |= _merge_replay_variable_samples(
        run.session,
        project_id=run.config.project_id,
        branch_id=run.catalog.replay_branch_id,
        cardinality_threshold=run.config.cardinality_threshold,
        accumulated={
            key: sample
            for key, sample in run.replay_samples.items()
            if len(cast(list[str], sample["values"])) != run.stored_sample_sizes.get(key)
        },
    )
    # Measured after the merge, which adds the values it cut to ``replay_samples``.
    run.stored_sample_sizes = {
        key: len(cast(list[str], sample["values"])) for key, sample in run.replay_samples.items()
    }


def _collect_chunks(run: _CollectionRun) -> bool:
    """Phase 2: query and store the window chunk by chunk; False once cancelled.

    Each chunk is its own bounded query, delete and upsert, so a long replay
    never reads the whole range at once. The top-N ranking is the exception: one
    un-bucketed pre-query over the whole window, shared by every chunk.
    """
    session, config, job = run.session, run.config, run.job
    logger.info(
        f"Collecting metrics: {run.time_from.isoformat()} to {run.time_to.isoformat()}, "
        f"interval={config.interval}, replay={run.is_replay}, "
        f"chunk={config.replay_chunk_interval or 'whole-window'} "
        f"({len(run.chunks)} sub-window(s))"
    )
    _sample_replay_json_paths(run)
    et_by_name: dict[str, EventType] = {}
    if scan_group_column(config) is not None:
        et_by_name = main_plan_event_types_by_name(session, config.project_id)

    with rank_top_n_once(run.adapter, run.time_from, run.time_to):
        for chunk_index, (chunk_from, chunk_to) in enumerate(run.chunks, start=1):
            if chunk_index <= run.resumed_chunks:
                continue

            # Cooperative cancellation: a user "stop" sets status=cancelled. Bail
            # out at the chunk boundary, leaving already-written metrics intact
            # and the job in its cancelled state (don't mark it completed/failed).
            status = session.execute(select(ScanJob.status).where(ScanJob.id == job.id)).scalar()
            if status == ScanJobStatus.cancelled.value:
                logger.info("collect_metrics for %s cancelled mid-run; stopping", config.id)
                return False

            if run.is_replay:
                _heartbeat_replay_progress(
                    run,
                    phase="collecting",
                    completed_chunks=chunk_index - 1,
                    current_chunk_index=chunk_index,
                )

            run.totals.add(
                process_chunk(
                    session,
                    adapter=run.adapter,
                    config=config,
                    interval_code=run.interval.code,
                    interval_delta=run.interval.delta,
                    regular_cols=run.regular_cols,
                    json_cols=run.json_cols,
                    json_value_path_map=run.json_value_path_map,
                    metrics_row_limit=run.metrics_row_limit,
                    is_replay=run.is_replay,
                    gen_results=run.catalog.gen_results,
                    single_result=run.catalog.single_result,
                    et_by_name=et_by_name,
                    replay_variables_by_token=run.catalog.replay_variables_by_token,
                    replay_variable_samples=run.replay_samples,
                    chunk_from=chunk_from,
                    chunk_to=chunk_to,
                    prefetched=run.tick_rows,
                    prior_shadow_counts=run.totals.shadow_counts,
                )
            )

            # Committed with the heartbeat that counts the chunk as completed: a
            # cancelled, failed or resumed replay never reads it again.
            _store_replay_samples(run)

            # Bump the job row after each chunk: chunk writes only touch metric
            # rows, and the staleness reaper fails a job whose ``updated_at``
            # stands still.
            if run.is_replay:
                _save_replay_cursor(run, completed_chunks=chunk_index)
                _heartbeat_replay_progress(run, phase="collecting", completed_chunks=chunk_index)
            else:
                job.updated_at = datetime.now(UTC)
                session.commit()

    if run.is_replay:
        _heartbeat_replay_progress(run, phase="finalizing", completed_chunks=len(run.chunks))
    logger.info(
        "Upserted %s event metrics + %s type metrics + "
        "%s event breakdown metrics + %s type breakdown metrics + "
        "%s distribution drift rows across %s sub-window(s)",
        run.totals.n_ev,
        run.totals.n_tp,
        run.totals.n_breakdown_ev,
        run.totals.n_breakdown_tp,
        run.totals.n_distribution_drifts,
        len(run.chunks),
    )
    return True


def _score_window(
    run: _CollectionRun,
    outcome: _DetectionOutcome,
    *,
    evaluation_start: datetime,
    hold_drops: bool,
) -> None:
    """Run both anomaly passes over the stored window."""
    session, config = run.session, run.config
    # The buckets a successful collection covered: a gap outside them is
    # excluded from a series instead of flagged as a fake drop. Read only as
    # deep as a pass in this run can consult it.
    covered_buckets = covered_buckets_from_scan_jobs(
        session,
        scan_config_id=config.id,
        delta=run.interval.delta,
        history_from=coverage_history_start(
            session,
            config,
            evaluation_start=evaluation_start,
            evaluation_end=run.time_to,
        ),
        current_window=(run.time_from, run.time_to),
    )
    # A replay withholds nothing: the detector deletes the whole evaluated
    # window and reinserts only up to the emission end, so an allowance would
    # drop the anomalies its newest buckets correctly carried, and no later run
    # reaches back to them. The cost is one possibly soft bucket at the edge of
    # a replay that ends at the live clock.
    settling_delay = (
        NO_INGESTION_SETTLING if run.is_replay else load_settling_delay(session, config.project_id)
    )
    outcome.anomalies = _recalculate_metric_anomalies(
        session,
        config,
        evaluation_start=evaluation_start,
        evaluation_end=run.time_to,
        covered_buckets=covered_buckets,
        settling_delay=settling_delay,
        hold_drops=hold_drops,
        held=outcome.held_counts,
    )
    outcome.breakdown_anomalies = _recalculate_metric_breakdown_anomalies(
        session,
        config,
        evaluation_start=evaluation_start,
        evaluation_end=run.time_to,
        covered_buckets=covered_buckets,
        settling_delay=settling_delay,
        hold_drops=hold_drops,
        held=outcome.held_counts,
    )


def _detect_and_dispatch(
    run: _CollectionRun, *, skip_detection: bool, evaluation_from: datetime | None
) -> _DetectionOutcome:
    """Phase 3: judge freshness, score the stored window, prepare its alerts.

    Reads the metrics this run stored, not the warehouse, so it runs once over
    the full window however many chunks fetched it.
    """
    session, config = run.session, run.config
    # A trailing window, not just the collected slice, so a re-collected bucket
    # has its flag refreshed.
    evaluation_start = min(
        run.time_from, run.time_to - run.interval.delta * ANOMALY_TRAILING_REEVAL_BUCKETS
    )
    if evaluation_from is not None:
        evaluation_start = min(evaluation_start, to_utc(evaluation_from))
    # Record source freshness and judge it. While the source is late, hold new
    # drop-direction volume anomalies so a delayed load does not alert across
    # every scope; replays never hold because live lateness does not apply.
    collected_at = datetime.now(UTC)
    freshness_judged_at = (
        collected_at
        if run.is_replay
        else live_judgement_clock(
            window_opened_at=run.window_opened_at,
            window_to=run.time_to,
            collected_at=collected_at,
        )
    )
    freshness = record_collection_freshness(
        session,
        config,
        window_from=run.time_from,
        window_to=run.time_to,
        collected_at=collected_at,
        is_replay=run.is_replay,
        judged_at=freshness_judged_at,
    )
    # A demo's "last updated" (the demo banner) is its newest collection.
    # A no-op UPDATE for a real project.
    session.execute(
        update(Project)
        .where(Project.id == config.project_id, Project.is_demo.is_(True))
        .values(demo_last_tick_at=datetime.now(UTC))
    )

    outcome = _DetectionOutcome(freshness_status=freshness.status)
    if not skip_detection:
        _score_window(
            run,
            outcome,
            evaluation_start=evaluation_start,
            hold_drops=not run.is_replay and is_holding(freshness),
        )
    # Window-free, unlike the anomaly passes: a release verdict describes the
    # CURRENT rollout, so it anchors on the newest stored bucket rather than on
    # the slice this run happened to collect.
    outcome.release_regressions = _recalculate_release_regressions(session, config)
    if not skip_detection:
        # A "Release <version>" marker is insert-only and never moves, so a
        # store-only run leaves it to the run that scores: a demo fills its older
        # history AFTER its newest days, and a release inside that gap would be
        # marked at the gap's far edge.
        outcome.release_annotations = _sync_release_annotations(session, config)
        # BEFORE the deliveries, so the alert quotes the split the UI shows.
        outcome.attributions = _recompute_attributions(
            session,
            config,
            evaluation_start=evaluation_start,
            evaluation_end=run.time_to,
        )
        outcome.delivery_ids = _prepare_alert_deliveries(
            session,
            config,
            scan_job_id=run.job.id,
            buffered=outcome.buffered_counts,
            # The "data is late" verdict on the same clock as the hold, so
            # the two can never disagree about this run.
            freshness_as_of=freshness_judged_at,
        )
    visible_signals = _get_visible_signal_scope_keys(session, config.id)
    outcome.signals_added = len(visible_signals - run.visible_signals_before)
    outcome.signals_removed = len(run.visible_signals_before - visible_signals)
    return outcome


def _count_unfilled_variable_contexts(session: Session, project_id: uuid.UUID) -> int:
    """Count non-excluded main-plan ``VariableValue`` contexts with ``observed_count == 0``.

    Convergence gauge for the sampler (wider than the candidate ring because it
    includes plain columns and sibling configs).
    """
    return session.execute(
        select(sa_func.count())
        .select_from(VariableValue)
        .join(Variable, VariableValue.variable_id == Variable.id)
        .where(
            VariableValue.project_id == project_id,
            VariableValue.branch_id == main_branch_id(session, project_id),
            VariableValue.observed_count == 0,
            Variable.excluded_from_scans.is_(False),
        )
    ).scalar_one()


def _summarise(run: _CollectionRun, outcome: _DetectionOutcome) -> dict[str, object]:
    """The run report stored on the job (``ScanJob.result_summary``)."""
    config, catalog, totals = run.config, run.catalog, run.totals
    generated = [
        result
        for result in (catalog.single_result, *catalog.gen_results.values())
        if result is not None
    ]
    details = [line for result in generated for line in result.details]
    if run.variables_retired:
        details.append(retired_details_line(run.variables_retired))
    # Said here because data match does not move for an archived event.
    if totals.archived_volume:
        details.append(
            f"Archived events still arriving: {len(totals.archived_identities_seen)} "
            f"identity(ies), {totals.archived_volume} row(s); excluded from data match"
        )

    summary: dict[str, object] = {
        "mode": METRICS_REPLAY_MODE if run.is_replay else METRICS_COLLECTION_MODE,
        "time_from": run.time_from.isoformat(),
        "time_to": run.time_to.isoformat(),
        "catalog_sync_skipped": run.is_replay,
        "variable_values_touched": len(run.replay_values_touched),
        "events_created": sum(result.events_created for result in generated),
        "events_skipped": sum(result.events_skipped for result in generated),
        "events_grouped": sum(result.events_grouped for result in generated),
        "variables_created": sum(result.variables_created for result in generated),
        "columns_analyzed": max((result.columns_analyzed for result in generated), default=0),
        "scan_row_limit": run.scan_row_limit,
        "scan_lookback_hours": config.scan_lookback_hours,
        "catalog_scan_window_from": run.catalog_window[0].isoformat(),
        "catalog_scan_window_to": run.catalog_window[1].isoformat(),
        "event_metrics": totals.n_ev,
        "type_metrics": totals.n_tp,
        "breakdown_event_metrics": totals.n_breakdown_ev,
        "breakdown_type_metrics": totals.n_breakdown_tp,
        "metrics_deleted": totals.metrics_deleted,
        "breakdown_metrics_deleted": totals.breakdown_metrics_deleted,
        "distribution_drifts": totals.n_distribution_drifts,
        "significant_distribution_drifts": totals.significant_distribution_drifts,
        "distribution_drifts_deleted": totals.distribution_drifts_deleted,
        "contract_violations_detected": catalog.contract_violations_detected,
        # Event-type groups whose whole check raised, and single expectations an
        # adapter declined while the rest ran. Without them "no violations" and
        # "no check" are the same 0.
        "contract_checks_failed": catalog.contract_checks_failed,
        "contract_expectations_skipped": catalog.contract_expectations_skipped,
        "anomalies_detected": outcome.anomalies,
        "breakdown_anomalies_detected": outcome.breakdown_anomalies,
        "release_regressions_detected": outcome.release_regressions,
        "release_annotations_created": outcome.release_annotations,
        "anomaly_attributions_computed": outcome.attributions,
        "signals_added": outcome.signals_added,
        "signals_removed": outcome.signals_removed,
        "alerts_queued": len(outcome.delivery_ids),
        # Alerts waiting for a later digest: "held 12" and "nothing matched"
        # would otherwise both read as ``alerts_queued: 0``.
        "alerts_buffered": sum(outcome.buffered_counts),
        "freshness_status": outcome.freshness_status,
        "signals_held": sum(outcome.held_counts),
        "metrics_row_limit": run.metrics_row_limit,
        "query_rows_scanned": totals.rows_scanned,
        "archived_event_volume": totals.archived_volume,
        "archived_events_still_arriving": len(totals.archived_identities_seen),
        "details": details,
    }
    if run.is_replay:
        summary.update(
            _build_replay_progress_summary(
                time_from_dt=run.time_from,
                time_to_dt=run.time_to,
                replay_chunk_interval=config.replay_chunk_interval,
                total_chunks=len(run.chunks),
                completed_chunks=len(run.chunks),
                phase="completed",
            )
        )
    else:
        sampling = catalog.json_path_sampling
        summary.update(
            {
                "json_path_ring_size": sampling.ring_size,
                "json_paths_sampled": sampling.paths_sampled,
                "json_paths_with_samples": sampling.paths_with_samples,
                "json_path_variables_typed": sampling.variables_typed,
                "json_path_variables_type_checked": sampling.variables_type_checked,
                "property_type_drifts": sampling.type_drifts_detected,
                "variable_values_written": sum(
                    result.variable_values_written for result in generated
                ),
                "variable_contexts_unfilled": _count_unfilled_variable_contexts(
                    run.session, config.project_id
                ),
            }
        )
    # Absent, not 0, when the run did not sweep; the "Variables retired" card
    # renders on ``!= null``.
    if run.variables_retired is not None:
        summary["variables_retired"] = run.variables_retired
    return summary


def _close_job(run: _CollectionRun, summary: dict[str, object]) -> None:
    """Store ``result_summary`` and mark the job ``completed`` unless closed already.

    Preserves a stale-reaper failure or late user cancel: reopening the row as
    ``completed`` would reset the dispatcher's failure streak.
    """
    job = run.job
    job.result_summary = summary
    closed_status = closed_by_someone_else(run.session, job.id)
    if closed_status is None:
        job.status = ScanJobStatus.completed.value
        job.completed_at = datetime.now(UTC)
    else:
        logger.warning(
            "collect_metrics %s finished but the job is already %s; leaving that status in place",
            job.id,
            closed_status,
        )
    run.session.commit()


def _publish_collection_update(
    project: Project, config: ScanConfig, job: ScanJob, status: ScanJobStatus
) -> None:
    realtime.publish_project_event(
        project.id,
        project.slug,
        realtime.EVENT_METRIC_COLLECTION_UPDATED,
        {"scan_config_id": str(config.id), "job_id": str(job.id), "status": status.value},
    )


def _announce(run: _CollectionRun, outcome: _DetectionOutcome) -> None:
    """After the commit: caches, live updates, notifications."""
    session, config = run.session, run.config
    project = session.get(Project, config.project_id)
    # A cached entry would keep the old signals and project summaries on screen
    # for its whole TTL.
    cache.sync_delete_prefix(cache.prefix_signals(config.project_id))
    if project is not None:
        cache.sync_delete(cache.key_projects_list(project.organization_id))
        _publish_collection_update(project, config, run.job, ScanJobStatus.completed)
        if (
            outcome.signals_added
            or outcome.signals_removed
            or outcome.anomalies
            or outcome.breakdown_anomalies
        ):
            realtime.publish_project_event(
                project.id,
                project.slug,
                realtime.EVENT_SIGNALS_UPDATED,
                {"scan_config_id": str(config.id)},
            )

    # Last and best-effort: anomalies are settled, and a failure here cannot
    # hold back deliveries or fail collection. Skipped for replays.
    if run.is_replay:
        return
    for topic in ("signals", "property_drifts"):
        try:
            produce_notifications(session, topic, config)
        except Exception:
            logger.exception("%s notifications failed for scan config %s", topic, config.id)


def _record_failure(session: Session, config: ScanConfig, job: ScanJob, exc: Exception) -> None:
    """Close the job as failed, unless someone else closed it first; never raises.

    Only a sanitized message reaches the user; the driver's detail is logged.
    """
    try:
        session.rollback()
        closed_status = closed_by_someone_else(session, job.id)
        if closed_status is None:
            job.status = ScanJobStatus.failed.value
            job.completed_at = datetime.now(UTC)
            job.error_message = user_facing_error(exc)
        else:
            logger.warning(
                "collect_metrics %s failed but the job is already %s; leaving that status in place",
                job.id,
                closed_status,
            )
        session.commit()
        project = session.get(Project, config.project_id)
        if project is not None:
            _publish_collection_update(project, config, job, ScanJobStatus.failed)
    except Exception:  # noqa: BLE001
        session.rollback()


def execute_collect_metrics(
    session: Session,
    scan_config_id: str,
    job_id: str | None = None,
    time_from: str | None = None,
    time_to: str | None = None,
    *,
    task_id: str | None = None,
    enqueue_delivery: Callable[[str], object] | None = None,
    skip_detection: bool = False,
    evaluation_from: datetime | None = None,
) -> dict[str, object]:
    """Body of :func:`collect_metrics`, on a session the caller owns; commits per chunk.

    Demo provisioning calls it directly. ``enqueue_delivery`` replaces
    ``queue_delivery``: the caller must queue the ids it receives, or no alert is
    sent. ``skip_detection`` stores the window but leaves anomalies, attribution,
    release markers and alerts to a later run. ``evaluation_from`` moves that later
    run's scoring start back over the history the earlier runs only stored.
    """
    adapter: BaseAdapter | None = None
    config: ScanConfig | None = None
    job: ScanJob | None = None
    try:
        config = session.get(ScanConfig, uuid.UUID(scan_config_id))
        if config is None:
            msg = f"ScanConfig {scan_config_id} not found"
            raise ValueError(msg)
        if not config.time_column or not config.interval:
            logger.info(f"ScanConfig {scan_config_id}: time_column or interval not set, skipping")
            return {"skipped": True}

        if job_id is not None:
            job = session.get(ScanJob, uuid.UUID(job_id))
            if job is None:
                msg = f"ScanJob {job_id} not found"
                raise ValueError(msg)
            if job.scan_config_id != config.id:
                msg = f"ScanJob {job_id} does not belong to ScanConfig {scan_config_id}"
                raise ValueError(msg)
            refusal = _refuse_closed_job(job)
            if refusal is not None:
                return {**refusal, "scan_config_id": scan_config_id}
        is_reclaimed = job is not None and job.status == ScanJobStatus.running.value
        job = _start_job(session, config, job, task_id=task_id)
        visible_signals_before = _get_visible_signal_scope_keys(session, config.id)

        ds = session.get(DataSource, config.data_source_id)
        if ds is None:
            msg = f"DataSource for config {scan_config_id} not found"
            raise ValueError(msg)
        adapter = _build_adapter(ds)
        adapter.test_connection()

        run = _prepare_run(
            session,
            config,
            job,
            adapter,
            is_demo_source=ds.db_type == DBType.demo,
            is_reclaimed=is_reclaimed,
            visible_signals_before=visible_signals_before,
            manual_time_from=time_from,
            manual_time_to=time_to,
        )
        _sync_run_catalog(run)
        _sweep_unused_variables(run)
        if not _collect_chunks(run):
            return {"cancelled": True, "scan_config_id": scan_config_id}
        outcome = _detect_and_dispatch(
            run, skip_detection=skip_detection, evaluation_from=evaluation_from
        )
        summary = _summarise(run, outcome)
        # Before the job closes: its commit is the one that makes the deliveries
        # visible, and their send jobs with them.
        enqueue = enqueue_delivery or partial(queue_delivery, session)
        for delivery_id in outcome.delivery_ids:
            enqueue(str(delivery_id))
        _close_job(run, summary)
        _announce(run, outcome)
        return summary
    except Exception as exc:
        logger.exception(f"Metrics collection failed for {scan_config_id}")
        if config is not None and job is not None:
            _record_failure(session, config, job, exc)
        else:
            session.rollback()
        raise
    finally:
        if adapter is not None:
            adapter.close()
