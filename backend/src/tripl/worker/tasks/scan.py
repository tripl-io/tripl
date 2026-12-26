"""Worker tasks for running data source scans.

The dry-run half ("what would this scan create?") lives in the sibling
``scan_dry_run`` module — split out for size, no behaviour change.
Its task is still named ``tripl.worker.tasks.scan.dry_run_scan_config_async``
because queued jobs carry that string.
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
from tripl.core.json_string_columns import scan_source_query
from tripl.core.plan_scope import main_branch_id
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
from tripl.services import app_settings_service
from tripl.worker.db import _build_adapter
from tripl.worker.registry import worker_task
from tripl.worker.search_reindex import reindex_main_branch_from_worker
from tripl.worker.tasks._errors import NO_EVENT_NAMING_MSG, ScanError, user_facing_error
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
from tripl.worker.utils.scan_naming import scan_group_column
from tripl.worker.utils.scan_preset import ensure_preset_event_type, preset_scan_columns
from tripl.worker.variable_sweep import retire_unused_variables, retired_details_line

logger = logging.getLogger(__name__)

# ``ScanError`` and ``user_facing_error`` live in ``_errors`` so the metrics
# task can sanitise its user-facing fields with the same logic.
__all__ = ["ScanError", "user_facing_error"]


def _task_id(task: object) -> str | None:
    """The job id of the running request, or None outside a worker.

    Recorded on the job so ``cancel_scan_job`` can best-effort cancel a job
    that is still queued — the invariant ``ScanJob.celery_task_id`` documents and
    which, until recently, only ``collect_metrics`` honoured, leaving the
    revoke branch unreachable for every catalog run and event-group apply.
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
    """The body of :func:`run_scan`, on a session the caller owns (and closes).

    Split out so demo provisioning runs the real catalog scan on the session it
    seeds with, rather than a copy of it; the task wraps it with the worker's
    own session. Commits as the task always has.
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
        # The project's organization's row-limit defaults, clamped to the
        # operator's ceiling (F20 PR9).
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
                raise ScanError(msg)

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
            raise ScanError(NO_EVENT_NAMING_MSG)

        # A true undo on a stop because neither ``generate_events`` nor
        # ``merge_existing_events_for_group_rules`` commits internally. A
        # generator that starts committing would turn this into a partial catalog.
        commit_unless_cancelled(session, job)
        # Scans mint variables and, before this, never retired one, so a project
        # whose warehouse holds a JSON column keyed by user-typed text grew a
        # permanent row per key. Sweeping here — after the commit,
        # before the reindex — keeps the catalog self-healing instead of relying
        # on somebody remembering the danger-zone button. It does not undo the
        # run above: a path enters ``all_paths`` only by appearing in a row, and
        # that row's event stores ``${col.path}``, so the reference check keeps
        # what was just minted. The one exception is a path carried solely by an
        # ARCHIVED event, whose field values a scan deliberately does not
        # rewrite — that variable is minted and swept in the same run, which is
        # the right outcome for a row nothing live refers to.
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
            # Emitted UNCONDITIONALLY, and a literal 0 is honest here: the sweep
            # above is not gated on anything, so a manual scan always sweeps and
            # 0 means "swept, found nothing". The scheduled path says the same
            # thing on every run but a REPLAY, which sweeps nothing and omits the
            # key precisely so its 0 cannot be read as "found nothing" — the one
            # difference there is that a run with no declared lookback judges
            # only the JSON-derived variables, so its 0 speaks for those alone
            # (``collect_metrics``). Without the key the run
            # reported the sweep only in ``details``, so the frontend's
            # "Variables retired" card — guarded on ``!= null`` — was structurally
            # unreachable for the one run type a user triggers deliberately, and
            # the docs telling the reader to read it against "Variables created"
            # silently failed there.
            "variables_retired": variables_retired,
            "columns_analyzed": result.columns_analyzed,
            "scan_row_limit": scan_row_limit,
            "scan_lookback_hours": config.scan_lookback_hours,
            "scan_window_from": scan_window[0].isoformat() if scan_window else None,
            "scan_window_to": scan_window[1].isoformat() if scan_window else None,
            "scan_rows_processed": scan_rows_processed,
            # The warehouse rows behind those combinations: the sum of the
            # ``_cnt`` every breakdown row carries, the population the dry run
            # reports as "sampled rows". ``scan_rows_processed`` alone put a
            # catalog run ~180x below its own dry run. Omitted when a row
            # carries no count, rather than guessed.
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
    """Handle scans where event_type_column groups rows into different event types.

    Returns ``(combined, per_group, scan_rows_processed, catalog_rows_scanned)``:
    the distinct combinations the breakdown returned and the warehouse rows
    behind them (``None`` when a row carries no count).

    Uses GROUPING SETS to compute per-group cardinalities in a single query,
    so a column that is high-cardinality globally may be low-cardinality
    inside a specific group (e.g. event.action within a given event.category).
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
        raise ScanError(msg)
    logger.info(f"Grouped scan: {len(group_values)} groups found for {col_name!r}")
    scan_rows_processed = sum(len(analysis.rows) for analysis in grouped_results.values())
    catalog_rows_scanned = _warehouse_rows(grouped_results.values())

    combined = GenerationResult()
    per_group_results: dict[str, GenerationResult] = {}

    # The SAME resolver the scheduled catalog sync uses (``catalog_sync`` ->
    # ``ensure_event_type_with_fields``), and it creates rather than skips. A
    # manual run used to only LOOK UP the event type by name and drop the whole
    # group when it was missing, which made a Catalog-only config — the mode
    # whose entire promise is "adds events and fields to your tracking plan when
    # you run it", and which by definition never reaches the scheduler — create
    # zero events forever, while the dry run promised the type "would be added".
    # It also handed ``generate_events`` only the
    # already-declared fields, so a new warehouse column stayed dropped from
    # event identities until the next scheduled tick declared it.
    #
    # ``skip_cols`` is the same set this function already passes to
    # ``generate_events`` as ``reserved_columns``, which reproduces the sync's
    # invariant exactly: a column denied a FieldDefinition is the same column the
    # generator stays quiet about. The resolver scopes to the main plan itself,
    # so no branch lookup is needed here.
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
        raise ScanError(msg)

    mark_running(session, job)

    # Apply-groups MUTATES the catalog — it rewrites rows and DELETES the
    # sources it folds — so like every other scan path it stays on the main
    # plan. A working branch deep-copies every EventType, FieldDefinition and
    # Event under fresh ids, so a DISTINCT over ``Event.event_type_id`` alone
    # returned each open branch's private copies too, and the merge then
    # deleted the branch author's events, analyst edits included, minting a
    # group event there that only main's reindex would ever have indexed.
    # ``Event.branch_id`` states the intent;
    # ``EventType.branch_id`` is the column the downstream load actually keys
    # on, since the merge re-selects by ``event_type_id``.
    #
    # NOT narrowed by this: on main the pass still folds every event type
    # that has any event, regardless of which scan config produced it.
    # ``Event`` carries no ``scan_config_id`` and this task has no warehouse
    # adapter, so there is no honest way to learn which event types are this
    # config's; that needs a product decision, not a query change.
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
    # AFTER the commit, exactly as run_scan does and for the same reason:
    # the reindex opens its own connection and cannot see this session's
    # uncommitted work, so running it earlier would index the pre-merge
    # state. Without it the group event a merge had just created carried no
    # search document until some unrelated later task happened to reindex
    # the branch — this was the one catalog-mutating task that never did.
    # The source event's documents go with the FK cascade, so
    # it is the survivor's missing row this repairs.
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
