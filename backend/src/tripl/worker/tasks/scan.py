"""Worker tasks for running data source scans.

The dry run ("what would this scan create?") lives in the sibling
``scan_dry_run`` module. Its task is still named
``tripl.worker.tasks.scan.dry_run_scan_config_async`` because queued jobs carry
that string.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from contextlib import closing

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.adapters.base import BaseAdapter, ColumnInfo
from tripl.core.analyzers._event_generator_merge import merge_existing_events_for_group_rules
from tripl.core.analyzers.cardinality import (
    BreakdownAnalysis,
    analyze_cardinality,
    analyze_cardinality_grouped,
)
from tripl.core.analyzers.event_generator import GenerationResult, generate_events
from tripl.core.analyzers.event_plan import breakdown_row_count
from tripl.core.analyzers.preview import build_json_paths_payload, build_preview_payload
from tripl.core.errors import CollectionError
from tripl.core.json_string_columns import scan_source_query
from tripl.core.plan_scope import main_branch_id
from tripl.core.scan_naming import scan_group_column
from tripl.core.scan_setup_preset import is_event_properties_preset
from tripl.jobs.catalog import APPLY_EVENT_GROUPS, PREVIEW_SCAN_CONFIG_ASYNC, RUN_SCAN
from tripl.jobs.db import _get_sync_session
from tripl.json_paths import group_json_value_paths
from tripl.models.data_source import DataSource
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.models.scan_preview_job import ScanPreviewJob
from tripl.observability.metrics import scan_runs_total
from tripl.services.settings import app_settings_service
from tripl.worker.db import _build_adapter
from tripl.worker.registry import worker_task
from tripl.worker.search_reindex import reindex_main_branch_from_worker
from tripl.worker.tasks._errors import NO_EVENT_NAMING_MSG, user_facing_error
from tripl.worker.tasks._job_runs import (
    commit_unless_cancelled,
    mark_running,
    publish_scan_job_event,
    run_draft_job,
    run_scan_job,
)
from tripl.worker.utils.event_types import ensure_event_type_with_fields
from tripl.worker.utils.query_windows import TimeWindow, resolve_lookback_window
from tripl.worker.utils.reserved_columns import reserved_catalog_columns
from tripl.worker.utils.scan_preset import ensure_preset_event_type, preset_scan_columns
from tripl.worker.variable_sweep import retire_unused_variables, retired_details_line

logger = logging.getLogger(__name__)

__all__ = ["user_facing_error"]


def _task_id(task: object) -> str | None:
    """Return the worker job id for ``task``, or ``None`` outside a worker.

    ``run_scan_job`` records it on ``ScanJob.celery_task_id`` once the job runs.
    A job still in the queue is cancellable only because ``start_job`` stores the
    id when it queues the job.
    """
    return getattr(getattr(task, "request", None), "id", None)


def _serialize_generation_result(result: GenerationResult) -> dict[str, object]:
    return {
        "col_meta": {
            column: {
                key: value
                for key, value in meta.items()
                if key in {"is_json", "is_low", "template", "json_passthrough_paths"}
            }
            for column, meta in result.col_meta.items()
        }
    }


def _serialize_generation_snapshot(
    result: GenerationResult,
    *,
    group_results: dict[str, GenerationResult] | None = None,
) -> dict[str, object]:
    """How this scan named its columns, for a replay to name old rows the same way.

    Events are left out: a replay reads them from the live catalog.
    """
    snapshot: dict[str, object] = {
        "version": 1,
        "single_result": _serialize_generation_result(result),
    }
    if group_results:
        snapshot["group_results"] = {
            group_name: _serialize_generation_result(group_result)
            for group_name, group_result in group_results.items()
        }
    return snapshot


@worker_task(RUN_SCAN, bind=True)
def run_scan(self: object, scan_config_id: str, job_id: str) -> dict[str, object]:
    """Execute a data source scan: connect, analyze columns, detect variables, generate events."""
    session = _get_sync_session()
    try:
        return execute_scan(session, scan_config_id, job_id, task_id=_task_id(self))
    finally:
        session.close()


def execute_scan(
    session: Session, scan_config_id: str, job_id: str, *, task_id: str | None = None
) -> dict[str, object]:
    """Run a catalog scan on a session the caller owns and closes.

    Commits as it goes. ``run_scan`` and demo provisioning both call it, so they
    run the same scan.
    """
    return run_scan_job(
        session,
        scan_config_id,
        job_id,
        _scan_catalog,
        task_name="run_scan",
        task_id=task_id,
        runs_total=scan_runs_total,
    )


def _scan_catalog(session: Session, config: ScanConfig, job: ScanJob) -> dict[str, object]:
    ds = session.get(DataSource, config.data_source_id)
    if ds is None:
        msg = f"DataSource for config {config.id} not found"
        raise ValueError(msg)

    mark_running(session, job)
    publish_scan_job_event(session, str(config.id), str(job.id), ScanJobStatus.running.value)

    with closing(_build_adapter(ds)) as adapter:
        adapter.test_connection()

        # Get columns from base query, excluding the time column
        columns = adapter.get_columns(scan_source_query(adapter, config))
        if config.time_column:
            columns = [c for c in columns if c.name != config.time_column]
        # The "event + properties" preset reads only the columns it needs.
        columns = preset_scan_columns(config, columns)
        logger.info(f"Found {len(columns)} columns in base query")
        json_value_paths = group_json_value_paths(config.json_value_paths)
        # Organization row-limit defaults, clamped to the operator ceiling.
        runtime_config = app_settings_service.get_runtime_config_sync(
            session, org_id=app_settings_service.project_org_id_sync(session, config.project_id)
        )
        scan_row_limit = config.scan_row_limit or runtime_config.scan_row_limit_default
        scan_window = resolve_lookback_window(
            time_column=config.time_column,
            lookback_hours=config.scan_lookback_hours,
        )

        # Resolve event type: either from config or detect from event_type_column
        if is_event_properties_preset(config.setup_preset):
            # Also gives the event type its two fields; see ``scan_preset``.
            ensure_preset_event_type(session, config, columns)
        event_type_id = config.event_type_id
        logger.info(
            "event_type_id=%s, event_type_column=%r",
            event_type_id,
            config.event_type_column,
        )
        if scan_group_column(config) is not None:
            # Event name column groups rows into different event types.
            # Use GROUPING SETS to get per-group cardinalities in one query.
            logger.info("Using grouped scan with GROUPING SETS")
            (
                result,
                group_results,
                scan_rows_processed,
                catalog_rows_scanned,
            ) = _scan_with_grouping(
                session,
                config.project_id,
                config,
                adapter,
                columns,
                scan_window=scan_window,
                row_limit=scan_row_limit,
            )
        elif event_type_id is not None:
            # Single event type scan — bulk cardinality (no grouping)
            analysis = analyze_cardinality(
                adapter,
                scan_source_query(adapter, config),
                columns,
                threshold=config.cardinality_threshold,
                json_value_paths=json_value_paths,
                time_column=config.time_column if scan_window else None,
                time_from=scan_window[0] if scan_window else None,
                time_to=scan_window[1] if scan_window else None,
                row_limit=scan_row_limit,
            )
            if analysis.row_limit_reached:
                msg = (
                    "The scan query reached the configured row limit "
                    f"({scan_row_limit}); increase scan_row_limit to avoid partial generation"
                )
                raise CollectionError(msg)

            event_type = session.get(EventType, event_type_id)
            if event_type is None:
                msg = f"EventType {event_type_id} not found"
                raise ValueError(msg)

            field_defs = {fd.name: fd for fd in event_type.field_definitions}
            result = generate_events(
                session,
                config.project_id,
                event_type_id,
                analysis,
                field_defs,
                cardinality_threshold=config.cardinality_threshold,
                event_type_column=config.event_type_column,
                time_column=config.time_column,
                event_name_format=config.event_name_format,
                event_group_rules=config.event_group_rules,
                reserved_columns=reserved_catalog_columns(config),
                scan_config_id=config.id,
                create_events=config.auto_create_events is not False,
            )
            group_results = None
            scan_rows_processed = len(analysis.rows)
            catalog_rows_scanned = _warehouse_rows([analysis])
        else:
            raise CollectionError(NO_EVENT_NAMING_MSG)

        # A true undo on a stop because neither ``generate_events`` nor
        # ``merge_existing_events_for_group_rules`` commits internally. A
        # generator that starts committing would turn this into a partial catalog.
        commit_unless_cancelled(session, job)
        # Retire variables that nothing refers to any more. Sweep after the
        # commit, so a later failure cannot roll the deletions back, and before
        # the reindex, so search sees the retired set. A variable this run minted
        # is kept because an event value stores its token, unless only events the
        # scan does not rewrite, such as archived ones, carry its path.
        variables_retired = retire_unused_variables(
            session,
            project_id=config.project_id,
            branch_id=main_branch_id(session, config.project_id),
        )
        if variables_retired:
            result.details.append(retired_details_line(variables_retired))
        reindex_main_branch_from_worker(session, config.project_id)

        logger.info(
            f"Scan completed: {result.events_created} events created, "
            f"{result.events_skipped} skipped, {result.variables_created} variables created"
        )
        return {
            "events_created": result.events_created,
            "events_skipped": result.events_skipped,
            "events_grouped": result.events_grouped,
            # Identities left out of the catalog because the config sends
            # unplanned events to the reconciliation inbox (0 when it creates them).
            "events_left_unplanned": result.events_left_unplanned,
            "variables_created": result.variables_created,
            # Always emitted, because a manual scan always sweeps. 0 does not prove
            # that nothing is unused: scalar-derived variables are not judged while
            # any project config lacks ``scan_lookback_hours``. A replay does not
            # sweep and omits the key, and the frontend then hides the card.
            "variables_retired": variables_retired,
            "columns_analyzed": result.columns_analyzed,
            "scan_row_limit": scan_row_limit,
            "scan_lookback_hours": config.scan_lookback_hours,
            "scan_window_from": scan_window[0].isoformat() if scan_window else None,
            "scan_window_to": scan_window[1].isoformat() if scan_window else None,
            "scan_rows_processed": scan_rows_processed,
            # Total warehouse rows behind the breakdown (sum of ``_cnt``);
            # omitted when any row lacks a count.
            **(
                {"catalog_rows_scanned": catalog_rows_scanned}
                if catalog_rows_scanned is not None
                else {}
            ),
            "details": result.details,
            "generation_snapshot": _serialize_generation_snapshot(
                result,
                group_results=group_results,
            ),
        }


def _scan_with_grouping(
    session: Session,
    project_id: uuid.UUID,
    config: ScanConfig,
    adapter: BaseAdapter,
    columns: list[ColumnInfo],
    scan_window: TimeWindow | None,
    row_limit: int,
) -> tuple[GenerationResult, dict[str, GenerationResult], int, int | None]:
    """Run a grouped scan using ``event_type_column`` and GROUPING SETS.

    Returns ``(combined, per_group, scan_rows_processed, catalog_rows_scanned)``
    with ``catalog_rows_scanned=None`` if any row lacks a count. Per-group
    cardinalities let globally high-cardinality columns stay low per group.
    """
    col_name = scan_group_column(config)
    if col_name is None:
        msg = "event_type_column is required for grouped scanning"
        raise ValueError(msg)

    group_values, grouped_results = analyze_cardinality_grouped(
        adapter,
        scan_source_query(adapter, config),
        columns,
        group_column=col_name,
        threshold=config.cardinality_threshold,
        json_value_paths=group_json_value_paths(config.json_value_paths),
        time_column=config.time_column if scan_window else None,
        time_from=scan_window[0] if scan_window else None,
        time_to=scan_window[1] if scan_window else None,
        row_limit=row_limit,
    )
    if any(analysis.row_limit_reached for analysis in grouped_results.values()):
        msg = (
            "Grouped scan query reached configured row limit "
            f"({row_limit}); increase scan_row_limit to avoid partial generation"
        )
        raise CollectionError(msg)
    logger.info(f"Grouped scan: {len(group_values)} groups found for {col_name!r}")
    scan_rows_processed = sum(len(analysis.rows) for analysis in grouped_results.values())
    catalog_rows_scanned = _warehouse_rows(grouped_results.values())

    combined = GenerationResult()
    per_group_results: dict[str, GenerationResult] = {}

    # Share ``ensure_event_type_with_fields`` with ``catalog_sync`` so manual
    # grouped runs auto-create missing main-branch event types and fields. Pass
    # the same ``skip_cols`` as ``reserved_columns`` to avoid spurious plan-gap
    # warnings on reserved columns.
    skip_cols = reserved_catalog_columns(config)

    for et_value in group_values:
        et = ensure_event_type_with_fields(session, project_id, et_value, columns, skip_cols)

        field_defs = {fd.name: fd for fd in et.field_definitions}
        # Use per-group cardinality results for this event type
        per_group_analysis = grouped_results[et_value]
        result = generate_events(
            session,
            project_id,
            et.id,
            per_group_analysis,
            field_defs,
            cardinality_threshold=config.cardinality_threshold,
            event_type_column=col_name,
            time_column=config.time_column,
            event_name_format=config.event_name_format,
            event_group_rules=config.event_group_rules,
            reserved_columns=skip_cols,
            scan_config_id=config.id,
            create_events=config.auto_create_events is not False,
        )
        combined.events_created += result.events_created
        combined.events_skipped += result.events_skipped
        combined.events_grouped += result.events_grouped
        combined.events_left_unplanned += result.events_left_unplanned
        combined.variables_created += result.variables_created
        combined.columns_analyzed = max(combined.columns_analyzed, result.columns_analyzed)
        combined.details.extend(result.details)
        per_group_results[et_value] = result

    return combined, per_group_results, scan_rows_processed, catalog_rows_scanned


def _warehouse_rows(analyses: Iterable[BreakdownAnalysis]) -> int | None:
    """Warehouse rows behind a breakdown: the sum of each row's ``_cnt``.

    ``None`` when any row carries no count column (``breakdown_row_count``'s
    contract), so the run report never prints a column value as a row count.
    """
    total = 0
    for analysis in analyses:
        for row in analysis.rows:
            count = breakdown_row_count(analysis, row)
            if count is None:
                return None
            total += count
    return total


@worker_task(APPLY_EVENT_GROUPS, bind=True)
def apply_event_groups(self: object, scan_config_id: str, job_id: str) -> dict[str, object]:
    """Apply saved scan group rules to existing catalog events."""
    session = _get_sync_session()
    try:
        return run_scan_job(
            session,
            scan_config_id,
            job_id,
            _apply_groups,
            task_name="apply_event_groups",
            task_id=_task_id(self),
        )
    finally:
        session.close()


def _apply_groups(session: Session, config: ScanConfig, job: ScanJob) -> dict[str, object]:
    if not config.event_group_rules:
        msg = "The scan config has no event group rules"
        raise CollectionError(msg)

    mark_running(session, job)

    # Scope to main on both ``Event.branch_id`` and ``EventType.branch_id``:
    # working branches deep-copy rows under new ids, and merging them would
    # delete analyst edits on open branches. Without ``config.event_type_id``,
    # all main-branch event types with events are folded because ``Event`` has
    # no ``scan_config_id``.
    plan_branch = main_branch_id(session, config.project_id)
    if config.event_type_id is not None:
        event_type_ids = [config.event_type_id]
    else:
        event_type_ids = list(
            session.execute(
                select(Event.event_type_id)
                .join(EventType, EventType.id == Event.event_type_id)
                .where(
                    Event.project_id == config.project_id,
                    Event.branch_id == plan_branch,
                    EventType.branch_id == plan_branch,
                )
                .distinct()
            ).scalars()
        )

    events_merged = merge_existing_events_for_group_rules(
        session,
        project_id=config.project_id,
        event_type_ids=event_type_ids,
        event_group_rules=config.event_group_rules,
        # The fold that combines two stored contexts demotes on this bound,
        # so it has to be the project's own. The parameter defaults to the
        # column default, which would silently be right for everyone who
        # never moved it and wrong for everyone who did.
        cardinality_threshold=config.cardinality_threshold,
    )

    # The fold is still pending here, so a stop discards it whole. After this
    # commit the deletes are durable and a stop cannot bring the sources back.
    commit_unless_cancelled(session, job)
    # Reindex after commit because the reindex opens its own session; source
    # event documents cascade-delete while the merged survivor needs indexing.
    reindex_main_branch_from_worker(session, config.project_id)

    return {
        "mode": "event_groups_apply",
        "events_merged": events_merged,
        "event_types_processed": len(event_type_ids),
        "event_group_rules": len(config.event_group_rules),
        "details": [
            (
                f"Applied {len(config.event_group_rules)} event group rule(s) "
                f"to {len(event_type_ids)} event type(s); merged {events_merged} event(s)"
            )
        ],
    }


@worker_task(PREVIEW_SCAN_CONFIG_ASYNC, bind=True)
def preview_scan_config_async(self: object, job_id: str) -> dict[str, object]:
    """Compute a scan-config preview for an unsaved draft, off the request path."""
    return run_draft_job(ScanPreviewJob, job_id, _compute_preview)


def _compute_preview(session: Session, job: ScanPreviewJob) -> dict[str, object]:
    ds = session.get(DataSource, job.data_source_id)
    if ds is None:
        msg = f"DataSource {job.data_source_id} not found"
        raise ValueError(msg)

    mark_running(session, job)

    preview_window = resolve_lookback_window(
        time_column=job.time_column,
        lookback_hours=job.scan_lookback_hours,
    )
    time_column = job.time_column if preview_window else None
    time_from, time_to = preview_window or (None, None)
    with closing(_build_adapter(ds)) as adapter:
        if job.include_json_paths:
            # Heavy half: enumerate nested JSON keys for the source query.
            return build_json_paths_payload(
                adapter,
                scan_source_query(adapter, job),
                list(job.json_value_paths or []),
                time_column=time_column,
                time_from=time_from,
                time_to=time_to,
            )
        # Fast half: columns + sample rows only, no JSON path discovery.
        return build_preview_payload(
            adapter,
            scan_source_query(adapter, job),
            job.row_limit,
            time_column=time_column,
            time_from=time_from,
            time_to=time_to,
            event_name_column=job.event_name_column,
            properties_column=job.properties_column,
        )
