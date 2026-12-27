"""Worker task for the scan dry run: "what would this scan create?".

The entry point is ``build_dry_run_payload``. The task name stays
``tripl.worker.tasks.scan.dry_run_scan_config_async`` although the module differs:
queued jobs carry that name, and renaming it would strand them.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping
from contextlib import closing
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.adapters.base import BaseAdapter, ColumnInfo
from tripl.core.analyzers.cardinality import (
    BreakdownAnalysis,
    analyze_cardinality,
    analyze_cardinality_grouped,
)
from tripl.core.analyzers.event_plan import (
    DEFAULT_MAX_EVENTS,
    breakdown_row_count,
    plan_events,
    unnamed_skip_detail,
)
from tripl.core.errors import CollectionError
from tripl.core.json_string_columns import scan_source_query
from tripl.core.name_template import NameFormatError
from tripl.core.plan_scope import main_branch_id
from tripl.core.scan_naming import scan_group_column
from tripl.core.scan_setup_preset import PRESET_EVENT_TYPE_NAME, is_event_properties_preset
from tripl.core.warehouse_types import is_complex_type
from tripl.jobs.catalog import DRY_RUN_SCAN_CONFIG_ASYNC
from tripl.json_paths import group_json_value_paths
from tripl.models.data_source import DataSource
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_dry_run_job import ScanDryRunJob
from tripl.worker.db import _build_adapter
from tripl.worker.registry import worker_task
from tripl.worker.tasks._errors import NO_EVENT_NAMING_MSG
from tripl.worker.tasks._job_runs import mark_running, run_draft_job
from tripl.worker.utils.event_types import event_type_name_rejection
from tripl.worker.utils.name_warnings import dry_run_name_warnings
from tripl.worker.utils.query_windows import TimeWindow, resolve_lookback_window
from tripl.worker.utils.reserved_columns import reserved_catalog_columns
from tripl.worker.utils.scan_preset import preset_scan_columns

# How many refused group values are spelled out before the rest are counted: a
# free-text grouping column can refuse hundreds. Always spell out the first one.
# Group order is the same in the run, so the run fails on that value and stores
# the same reason, prefixed with "Scan failed:".
_MAX_REFUSAL_ERRORS = 3


@dataclass
class _DryRunTarget:
    """One event type a dry-run would write into, and the rows that reach it."""

    name: str
    event_type: EventType | None
    analysis: BreakdownAnalysis
    # True on grouped and preset paths, which auto-create missing fields via
    # ``ensure_event_type_with_fields``. False on single-event-type paths where
    # columns without a FieldDefinition are dropped and reported as unmapped.
    may_create_fields: bool
    # The only columns a field may be created for, when narrower than "every
    # unreserved column": the preset creates the event and properties fields
    # alone (``ensure_preset_event_type``).
    creatable_columns: frozenset[str] | None = None


def _dry_run_targets(
    session: Session,
    config: ScanConfig,
    adapter: BaseAdapter,
    columns: list[ColumnInfo],
    *,
    scan_window: TimeWindow | None,
    row_limit: int,
) -> tuple[list[_DryRunTarget], list[str]]:
    """Resolve dry-run targets and refused group names matching a real scan.

    Returns ``(targets, refusals)`` using ``event_type_name_rejection`` rather
    than raising so ``build_dry_run_payload`` can report refusals under ``errors``.
    """
    json_value_paths = group_json_value_paths(config.json_value_paths)
    source = scan_source_query(adapter, config)
    common = {
        "threshold": config.cardinality_threshold,
        "json_value_paths": json_value_paths,
        "time_column": config.time_column if scan_window else None,
        "time_from": scan_window[0] if scan_window else None,
        "time_to": scan_window[1] if scan_window else None,
        "row_limit": row_limit,
    }

    if is_event_properties_preset(config.setup_preset):
        # The run files the events under the chosen event type, or finds or
        # creates the preset's own, and gives it the two fields
        # (``ensure_preset_event_type``). A draft may name no event type yet: the
        # API picks the preset's one when the scan is saved.
        analysis = analyze_cardinality(adapter, source, columns, **common)  # type: ignore[arg-type]
        preset_type = (
            session.get(EventType, config.event_type_id)
            if config.event_type_id is not None
            else session.execute(
                select(EventType).where(
                    EventType.project_id == config.project_id,
                    EventType.branch_id == main_branch_id(session, config.project_id),
                    EventType.name == PRESET_EVENT_TYPE_NAME,
                )
            ).scalar_one_or_none()
        )
        return (
            [
                _DryRunTarget(
                    name=preset_type.name if preset_type is not None else PRESET_EVENT_TYPE_NAME,
                    event_type=preset_type,
                    analysis=analysis,
                    may_create_fields=True,
                    creatable_columns=frozenset(
                        column
                        for column in (config.event_name_column, config.properties_column)
                        if column
                    ),
                )
            ],
            [],
        )

    if config.event_type_id is not None:
        analysis = analyze_cardinality(adapter, source, columns, **common)  # type: ignore[arg-type]
        event_type = session.get(EventType, config.event_type_id)
        if event_type is None:
            msg = f"EventType {config.event_type_id} not found"
            raise ValueError(msg)
        # No refusal on this path: the event type already exists and was named
        # by a person through the API, which enforces the same bound.
        return (
            [
                _DryRunTarget(
                    name=event_type.name,
                    event_type=event_type,
                    analysis=analysis,
                    may_create_fields=False,
                )
            ],
            [],
        )

    group_column = scan_group_column(config)
    if group_column is None:
        raise CollectionError(NO_EVENT_NAMING_MSG)

    group_values, grouped = analyze_cardinality_grouped(
        adapter,
        source,
        columns,
        group_column=group_column,
        **common,  # type: ignore[arg-type]
    )
    plan_branch = main_branch_id(session, config.project_id)
    targets: list[_DryRunTarget] = []
    refusals: list[str] = []
    for value in group_values:
        # Use the same ``event_type_name_rejection`` guard as
        # ``ensure_event_type_with_fields`` and omit refused values from
        # ``targets`` so they report as errors rather than promised events.
        rejection = event_type_name_rejection(value)
        if rejection is not None:
            refusals.append(rejection)
            continue
        event_type = session.execute(
            select(EventType).where(
                EventType.project_id == config.project_id,
                EventType.branch_id == plan_branch,
                EventType.name == value,
            )
        ).scalar_one_or_none()
        targets.append(
            _DryRunTarget(
                name=value,
                event_type=event_type,
                analysis=grouped[value],
                may_create_fields=True,
            )
        )
    return targets, refusals


def _existing_event_identities(
    session: Session, project_id: uuid.UUID, event_type_id: uuid.UUID
) -> set[str]:
    """Scan identities already in the plan for this event type.

    Keyed on ``source_name`` for the same reason ``generate_events`` dedups on
    it: a user may rename ``name`` freely, and matching on the display name would
    report an already-catalogued event as new.
    """
    branch = main_branch_id(session, project_id)
    query = select(Event.source_name, Event.name).where(
        Event.project_id == project_id,
        Event.event_type_id == event_type_id,
    )
    if branch is not None:
        query = query.where(Event.branch_id == branch)
    return {
        source_name or name for source_name, name in session.execute(query) if (source_name or name)
    }


def _shared_new_name_warning(
    counts_by_identity: Mapping[tuple[str, str], int],
    *,
    existing_identities: Collection[tuple[str, str]],
) -> str | None:
    """The warning for new names more than one event type shares, if any.

    The inbox is unique on the identity alone (``_build_shadow_candidate_rows``
    folds the types), so a name two types share becomes ONE inbox row, under
    the busier type, and Accept creates it for that type only.
    """
    types_by_new_name: dict[str, set[str]] = {}
    for type_name, identity in counts_by_identity:
        if (type_name, identity) not in existing_identities:
            types_by_new_name.setdefault(identity, set()).add(type_name)
    shared = sorted(name for name, types in types_by_new_name.items() if len(types) > 1)
    if not shared:
        return None
    shown = ", ".join(repr(name) for name in shared[:3])
    more = f" and {len(shared) - 3} more" if len(shared) > 3 else ""
    return (
        f"{len(shared)} new event name(s) appear under more than one event type "
        f"({shown}{more}). The reconciliation inbox lists each name once, under "
        "the type with the most volume, and Accept adds it to that type only."
    )


def build_dry_run_payload(
    session: Session,
    adapter: BaseAdapter,
    config: ScanConfig,
    *,
    sample_row_limit: int,
) -> dict[str, object]:
    """Compute what this scan would create without writing to the database.

    Uses ``plan_events`` (shared with ``generate_events``) so preview names match
    a real run. Reports lookback window, sample cap, and event cap directly
    without extrapolating table-wide totals.
    """
    columns = adapter.get_columns(scan_source_query(adapter, config))
    if config.time_column:
        columns = [c for c in columns if c.name != config.time_column]
    # The preset reads only its own columns, as the run does; a missing or
    # non-JSON column fails the dry run with the run's own message.
    columns = preset_scan_columns(config, columns)
    scan_window = resolve_lookback_window(
        time_column=config.time_column,
        lookback_hours=config.scan_lookback_hours,
    )
    # Compute ``reserved_catalog_columns`` here rather than in ``core``, which
    # cannot import ``worker``.
    skip_cols = reserved_catalog_columns(config)

    targets, refusals = _dry_run_targets(
        session,
        config,
        adapter,
        columns,
        scan_window=scan_window,
        row_limit=sample_row_limit,
    )

    # Key by ``(event_type_name, identity)`` rather than identity alone:
    # ``generate_events`` deduplicates per ``event_type_id``, so matching names
    # across two groups produce two distinct Events.
    counts_by_identity: dict[tuple[str, str], int] = {}
    rule_by_identity: dict[tuple[str, str], str] = {}
    display_by_identity: dict[tuple[str, str], str] = {}
    existing_identities: set[tuple[str, str]] = set()
    fields: list[dict[str, object]] = []
    templated: dict[str, dict[str, object]] = {}
    warnings: list[str] = []
    errors: list[str] = []
    known_field_names: set[str] = set()
    max_events_reached = False
    unnamed_total = 0

    # First, and as errors rather than warnings: a refused value is not a
    # partiality in the preview, it is a run that will not finish.
    errors.extend(refusals[:_MAX_REFUSAL_ERRORS])
    if len(refusals) > _MAX_REFUSAL_ERRORS:
        extra = len(refusals) - _MAX_REFUSAL_ERRORS
        noun = "value" if extra == 1 else "values"
        errors.append(f"{extra} further Event name column {noun} cannot name an event type either.")

    for target in targets:
        existing_fds = (
            {fd.name: fd.id for fd in target.event_type.field_definitions}
            if target.event_type is not None
            else {}
        )
        field_ids: dict[str, uuid.UUID] = dict(existing_fds)
        if target.event_type is None:
            warnings.append(
                f"Event type {target.name!r} is not in your plan yet and would be added"
            )
        if target.may_create_fields:
            for column in columns:
                if column.name in skip_cols or column.name in field_ids:
                    continue
                if (
                    target.creatable_columns is not None
                    and column.name not in target.creatable_columns
                ):
                    continue
                # A hypothetical id: nothing is written, but the planner keys
                # field values on one, and a column with no id is dropped from
                # the event name entirely.
                field_ids[column.name] = uuid.uuid4()
                fields.append(
                    {
                        "name": column.name,
                        "type": "json" if is_complex_type(column.type_name) else "string",
                        "status": "new",
                        "event_type": target.name,
                    }
                )
        known_field_names |= set(field_ids)

        try:
            plan = plan_events(
                target.analysis,
                field_ids,
                cardinality_threshold=config.cardinality_threshold,
                event_type_column=config.event_type_column,
                time_column=config.time_column,
                event_name_format=config.event_name_format,
                event_group_rules=config.event_group_rules,
                reserved_columns=skip_cols,
                max_events=DEFAULT_MAX_EVENTS,
            )
        except NameFormatError as exc:
            # Record as a non-fatal error so the preview surfaces unknown format
            # keys directly instead of failing behind a generic error banner.
            errors.append(str(exc))
            continue

        # Aggregate per-target unnamed-row counts into one warning below;
        # ``generate_events`` keeps per-type lines for its run log.
        skip_line = unnamed_skip_detail(plan.events_unnamed) if plan.events_unnamed else None
        unnamed_total += plan.events_unnamed
        warnings.extend(detail for detail in plan.details if detail != skip_line)
        max_events_reached = max_events_reached or plan.truncated
        for col_name, meta in plan.col_meta.items():
            if meta.get("is_json") or meta.get("is_low") or col_name in templated:
                continue
            card = target.analysis.results.get(col_name)
            templated[col_name] = {
                "column": col_name,
                "distinct_values": card.count if card is not None else 0,
                "threshold": config.cardinality_threshold,
            }

        if target.event_type is not None:
            existing_identities |= {
                (target.name, identity)
                for identity in _existing_event_identities(
                    session, config.project_id, target.event_type.id
                )
            }
        for planned in plan.events:
            key = (target.name, planned.name)
            counts_by_identity[key] = counts_by_identity.get(key, 0) + (
                planned.row_count if planned.row_count is not None else 1
            )
            display_by_identity.setdefault(key, planned.name)
            if planned.matched_rule_name is not None:
                rule_by_identity.setdefault(key, planned.matched_rule_name)

    if unnamed_total:
        warnings.append(unnamed_skip_detail(unnamed_total))
    # A run with ``auto_create_events`` off creates none of the "new" rows below,
    # so the preview must not read as a promise.
    new_identities = sum(1 for key in counts_by_identity if key not in existing_identities)
    if config.auto_create_events is False and new_identities:
        warnings.append(
            f"This scan sends undocumented events to the reconciliation inbox: the "
            f"{new_identities} new event(s) below would not be added to the tracking plan. "
            "They appear under Reconciliation once metrics are collected."
        )
        shared_warning = _shared_new_name_warning(
            counts_by_identity, existing_identities=existing_identities
        )
        if shared_warning is not None:
            warnings.append(shared_warning)

    breakdown_combinations = sum(len(t.analysis.rows) for t in targets)
    sampled_rows = sum(
        breakdown_row_count(t.analysis, row) or 1 for t in targets for row in t.analysis.rows
    )
    sample_is_complete = not any(t.analysis.row_limit_reached for t in targets)
    # "exact" needs BOTH: a complete sample AND no lookback window. A window is a
    # second, independent partiality — an event absent from the last 24h is not
    # an event that will not be created.
    count_confidence = "exact" if sample_is_complete and scan_window is None else "sampled"

    # Combinatorial explosions and near-duplicates among the new names.
    # Best-effort: a failure is logged and does not fail the preview. Kept out of
    # ``warnings``, which describes what the run itself would do or skip.
    new_names_by_type: dict[str, list[str]] = {}
    for key in counts_by_identity:
        if key not in existing_identities:
            new_names_by_type.setdefault(key[0], []).append(display_by_identity[key])
    name_warnings = dry_run_name_warnings(
        session,
        config.project_id,
        new_names_by_type=new_names_by_type,
        event_type_ids={
            target.name: target.event_type.id if target.event_type is not None else None
            for target in targets
        },
        name_format=config.event_name_format,
        cardinality_threshold=config.cardinality_threshold,
    )

    events = [
        {
            "name": display_by_identity[key],
            "source_name": key[1],
            "event_type": key[0],
            "approx_row_count": count,
            "share_of_sample": (count / sampled_rows) if sampled_rows else 0.0,
            "status": "existing" if key in existing_identities else "new",
            "grouped_by_rule": rule_by_identity.get(key),
            "count_confidence": count_confidence,
        }
        for key, count in sorted(counts_by_identity.items(), key=lambda item: (-item[1], item[0]))
    ]

    return {
        "window_from": scan_window[0].isoformat() if scan_window else None,
        "window_to": scan_window[1].isoformat() if scan_window else None,
        "sampled_rows": sampled_rows,
        "sample_row_limit": sample_row_limit,
        "sample_is_complete": sample_is_complete,
        "breakdown_combinations": breakdown_combinations,
        "events": events,
        # An incomplete sample means distinct events may exist that this pass
        # never looked at, so the caller must say "at least N", never "N".
        "events_truncated": not sample_is_complete,
        "max_events_reached": max_events_reached,
        "fields": fields,
        "templated_columns": list(templated.values()),
        "reserved_columns": sorted(skip_cols),
        # Report unmapped columns only when at least one target was analyzed;
        # an empty window or all-refused groups leave ``known_field_names`` empty.
        "unmapped_columns": sorted(
            c.name for c in columns if c.name not in skip_cols and c.name not in known_field_names
        )
        if targets
        else [],
        "warnings": warnings,
        "errors": errors,
        "name_warnings": name_warnings,
    }


def _dry_run_config(session: Session, job: ScanDryRunJob) -> ScanConfig:
    """Return the saved ``ScanConfig`` or an unflushed transient draft stand-in.

    Constructing a transient ``ScanConfig`` (never added to ``session``) lets
    ``reserved_catalog_columns`` run identically on drafts and saved configs.
    """
    if job.scan_config_id is not None:
        config = session.get(ScanConfig, job.scan_config_id)
        if config is None:
            msg = f"ScanConfig {job.scan_config_id} not found"
            raise ValueError(msg)
        return config

    if job.data_source_id is None or not job.base_query:
        msg = f"ScanDryRunJob {job.id} carries neither a scan config nor a draft"
        raise ValueError(msg)

    return ScanConfig(
        project_id=job.project_id,
        data_source_id=job.data_source_id,
        name="(dry run)",
        base_query=job.base_query,
        event_type_id=job.event_type_id,
        event_type_column=job.event_type_column,
        time_column=job.time_column,
        event_name_format=job.event_name_format,
        event_group_rules=list(job.event_group_rules or []),
        json_value_paths=list(job.json_value_paths or []),
        setup_preset=job.setup_preset,
        event_name_column=job.event_name_column,
        properties_column=job.properties_column,
        json_string_columns=list(job.json_string_columns or []),
        cardinality_threshold=job.cardinality_threshold,
        app_version_column=job.app_version_column,
        platform_column=job.platform_column,
        scan_lookback_hours=job.scan_lookback_hours,
        auto_create_events=job.auto_create_events,
    )


@worker_task(DRY_RUN_SCAN_CONFIG_ASYNC, bind=True)
def dry_run_scan_config_async(self: object, job_id: str) -> dict[str, object]:
    """Compute "what would this scan create?" off the request path.

    A dry-run runs the same ``GROUP BY ALL`` a real scan runs, so it is strictly
    slower than the preview that already needed a worker job.
    """
    return run_draft_job(ScanDryRunJob, job_id, _compute_dry_run)


def _compute_dry_run(session: Session, job: ScanDryRunJob) -> dict[str, object]:
    config = _dry_run_config(session, job)
    ds = session.get(DataSource, config.data_source_id)
    if ds is None:
        msg = f"DataSource {config.data_source_id} not found"
        raise ValueError(msg)

    mark_running(session, job)

    with closing(_build_adapter(ds)) as adapter:
        return build_dry_run_payload(
            session,
            adapter,
            config,
            sample_row_limit=job.sample_row_limit,
        )
