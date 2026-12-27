"""Phase 1 of metrics collection: catalog sync via the scan pipeline.

Phase 1 also samples the observed values of JSON-path variables, which is not
the scan pipeline's own work but has to happen here: it is the one point in a
collection job that runs ONCE, before the per-chunk metric loop, so a replay's
hundreds of chunks cannot multiply it. See ``_collect_json_path_samples``.
"""

from __future__ import annotations

import copy
import dataclasses
import logging
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import func as sa_func
from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.adapters.base import BaseAdapter, ColumnInfo
from tripl.core.analyzers._event_generator_variables import (
    SCAN_PROVENANCE_DESCRIPTION,
    VARIABLE_VALUE_SAMPLE_LIMIT,
    VariableIndex,
)
from tripl.core.analyzers._json_object_properties import is_object_property
from tripl.core.analyzers.cardinality import (
    BreakdownAnalysis,
    _is_json_type,
    analyze_cardinality,
    analyze_cardinality_grouped,
)
from tripl.core.analyzers.event_generator import GenerationResult, generate_events
from tripl.core.analyzers.event_plan import OBJECT_PROPERTY_SCHEMA
from tripl.core.errors import CollectionError
from tripl.core.intervals import INTERVALS
from tripl.core.json_string_columns import scan_source_query
from tripl.core.plan_scope import main_branch_id
from tripl.core.property_drift import (
    is_typed_by_hand_or_scan,
    judged_token,
    settle_type_findings,
    type_findings,
)
from tripl.core.property_schema import infer_property_type
from tripl.core.scan_naming import scan_group_column
from tripl.core.scan_setup_preset import is_event_properties_preset
from tripl.json_paths import decode_json_path_value, format_json_path_value
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.scan_config import ScanConfig
from tripl.models.variable import Variable
from tripl.models.variable_value import VariableValue
from tripl.worker.tasks._errors import NO_EVENT_NAMING_MSG
from tripl.worker.tasks.metrics.generation import (
    _build_variable_lookup,
    _load_existing_generation_results,
    groups_in_scan,
)
from tripl.worker.tasks.metrics.schema_drift import (
    _detect_event_type_drift,
    _detect_field_contract_violations,
)
from tripl.worker.utils.event_types import ensure_event_type_with_fields
from tripl.worker.utils.scan_preset import ensure_preset_event_type

if TYPE_CHECKING:
    from tripl.worker.utils.query_windows import TimeWindow

logger = logging.getLogger(__name__)

# Source rows the observed-value sampler reads. A FLAT limit, so the cost of a
# run does not grow with the number of paths sampled, with the project's size or
# with the collection window — unlike the breakdown and bucketed queries, which
# it must stay a rounding error beside. 500 is a small fraction of what one tick
# already scans on the largest config here, and ample for a 20-value sample: a
# value that shows up in none of 500 rows is not one the plan needs listed.
_SAMPLE_ROW_LIMIT = 500

# Distinct values kept per path. Imported rather than restated because
# ``sample_variable_values`` truncates the stored list to exactly this — asking
# the warehouse for more would buy rows that are thrown away on arrival.
_SAMPLE_VALUES_PER_PATH = VARIABLE_VALUE_SAMPLE_LIMIT

# Max unfilled JSON paths sampled per run. Self-extinguishing once every context
# holds an observation, so converged projects issue only the candidate queries.
_SAMPLED_PATHS_PER_RUN = 200

# Max already-observed untyped variables checked per run for type backfill
# (``_type_backfill_candidates``). Shares the same column-level adapter call as
# unfilled paths and drains once because each checked variable is stamped.
_TYPE_BACKFILL_PER_RUN = 50

# Paths the adapter may enumerate while looking for the ones we asked about.
# Matches the replay sampler's limit in ``tasks``; both are a guard against a
# pathological document, not a tuning knob.
_PATH_DISCOVERY_LIMIT = 2000


@dataclass(frozen=True)
class JsonPathSampling:
    """One scheduled run's JSON-path samples, inferred types, and visibility counters.

    Surfaced in ``result_summary`` (``variable_values_touched`` tracks replay only).
    ``ring_size > paths_sampled`` signals backlog; ``paths_sampled > paths_with_samples``
    signals paths absent in the sampled rows.
    """

    samples: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    # Map column and path to ``(variable_type, json_schema)`` inferred from decoded
    # samples before ``_formatted_samples`` converts them to text.
    types: dict[str, dict[str, tuple[str, dict[str, Any] | None]]] = field(default_factory=dict)
    # Map column and path to decoded objects used to check object-property key drift.
    objects: dict[str, dict[str, list[dict[str, Any]]]] = field(default_factory=dict)
    # Map column and path to non-object inferred types in samples mixed with objects.
    mixed_objects: dict[str, dict[str, list[tuple[str, dict[str, Any] | None]]]] = field(
        default_factory=dict
    )
    ring_size: int = 0
    paths_sampled: int = 0
    paths_with_samples: int = 0
    variables_typed: int = 0
    type_drifts_detected: int = 0
    # Every ``column.path`` this run asked about in a successful adapter call, including
    # paths that returned no values. ``sync_catalog`` stamps their untyped variables
    # ``type_checked_at`` after typing, so a path without values does not hold a
    # backfill slot on every run.
    type_checked_paths: frozenset[str] = frozenset()
    variables_type_checked: int = 0


@dataclass
class CatalogSyncResult:
    gen_results: dict[str, GenerationResult] = field(default_factory=dict)
    single_result: GenerationResult | None = None
    contract_violations_detected: int = 0
    # Event-type groups whose contracts could not be evaluated at all this run —
    # the denominator that keeps the line above honest. Without it a run that
    # checked nothing and a run that found nothing report the same 0, which is
    # how a contract the warehouse had stopped accepting could go unnoticed
    # indefinitely. Counted per group, because that is the unit the check runs
    # in: one bad contract does not cost the groups beside it their check.
    contract_checks_failed: int = 0
    # Single expectations an adapter declined while the rest of the check ran —
    # an engine-refused pattern, a REPEATED column on BigQuery, a non-finite
    # bound. A different unit from the line above, so a separate number: one
    # refused pattern is not a whole event type going unchecked, but it is a
    # contract that is no longer being evaluated.
    contract_expectations_skipped: int = 0
    replay_branch_id: uuid.UUID | None = None
    # Stays at its zero default on replay: replay has its own sampler in
    # ``tasks`` and reports through ``variable_values_touched``; only scheduled
    # runs fill this, and only scheduled summaries surface it.
    json_path_sampling: JsonPathSampling = field(default_factory=JsonPathSampling)
    # Use VariableIndex, not a name-keyed dict: replay matches tokens through
    # bindings and source_name because shortened display names differ from paths.
    replay_variables_by_token: VariableIndex = field(default_factory=VariableIndex)
    replay_events: list[Event] = field(default_factory=list)


def _branch_variables(
    session: Session, *, project_id: uuid.UUID, branch_id: uuid.UUID | None
) -> list[Variable]:
    """The branch's variables in a stable order, as the database holds them now.

    ``populate_existing``: a run reads them once to choose what to sample and
    again after the warehouse answered, and a type a person set in between must
    be the one its helpers see.
    """
    query = select(Variable).where(Variable.project_id == project_id)
    if branch_id is not None:
        query = query.where(Variable.branch_id == branch_id)
    return list(
        session.execute(
            query.order_by(Variable.source_name, Variable.id).execution_options(
                populate_existing=True
            )
        ).scalars()
    )


@dataclass(frozen=True)
class _ObservedRange:
    """The smallest and largest ``observed_count`` over one variable's contexts."""

    lowest: int
    highest: int


def _observed_ranges(
    session: Session, *, project_id: uuid.UUID, branch_id: uuid.UUID | None
) -> dict[uuid.UUID, _ObservedRange]:
    """Per variable; one with no contexts at all is absent."""
    query = (
        select(
            VariableValue.variable_id,
            sa_func.min(VariableValue.observed_count),
            sa_func.max(VariableValue.observed_count),
        )
        .where(VariableValue.project_id == project_id)
        .group_by(VariableValue.variable_id)
    )
    if branch_id is not None:
        query = query.where(VariableValue.branch_id == branch_id)
    return {
        variable_id: _ObservedRange(lowest, highest)
        for variable_id, lowest, highest in session.execute(query)
    }


def _json_paths_of(variable: Variable, json_columns: Collection[str]) -> list[tuple[str, str]]:
    """``(column, path)`` for each warehouse identity over one of ``json_columns``."""
    split = (token.partition(".") for token in VariableIndex.source_tokens_of(variable))
    return [(column, path) for column, _, path in split if path and column in json_columns]


def _sampled_as[T](variable: Variable, by_token: Mapping[str, T]) -> T | None:
    """The entry of the first warehouse identity of ``variable`` that has one."""
    return next(
        (
            by_token[token]
            for token in VariableIndex.source_tokens_of(variable)
            if token in by_token
        ),
        None,
    )


def _by_token[T](by_column: Mapping[str, Mapping[str, T]]) -> dict[str, T]:
    return {
        f"{column}.{path}": value
        for column, paths in by_column.items()
        for path, value in paths.items()
    }


def _unfilled_json_path_candidates(
    variables: Sequence[Variable],
    observed: Mapping[uuid.UUID, _ObservedRange],
    *,
    json_columns: Collection[str],
) -> list[tuple[str, str]]:
    """Return sorted ``(column, path)`` pairs of variables with at least one unfilled context.

    A later event or another scan config adds its own empty context to a filled variable. One with
    no contexts has no row to fill: keeping it would bloat the ring and starve fillable paths.
    Test ``observed_count``, not ``values``: PostgreSQL cannot compare ``sa.JSON`` with ``=``.
    """
    candidates: set[tuple[str, str]] = set()
    for variable in variables:
        contexts = observed.get(variable.id)
        if not variable.excluded_from_scans and contexts is not None and contexts.lowest <= 0:
            candidates.update(_json_paths_of(variable, json_columns))
    return sorted(candidates)


def _is_untyped_scan_variable(variable: Variable) -> bool:
    """Return True for a scan-minted variable nobody has typed yet.

    Matches default ``string``, no schema, scan description, and not excluded.
    Shared by type backfill and ``_apply_inferred_types``.
    """
    return (
        variable.variable_type == "string"
        and variable.json_schema is None
        and variable.description == SCAN_PROVENANCE_DESCRIPTION
        and not variable.excluded_from_scans
    )


def _type_backfill_candidates(
    variables: Sequence[Variable],
    observed: Mapping[uuid.UUID, _ObservedRange],
    *,
    json_columns: Collection[str],
    limit: int = _TYPE_BACKFILL_PER_RUN,
) -> list[tuple[str, str]]:
    """Return up to ``limit`` variables' ``(column, path)`` pairs for type backfill.

    Selects untyped scan-owned variables (``_is_untyped_scan_variable``) with
    ``highest > 0`` and ``type_checked_at IS NULL``. ``sync_catalog`` stamps
    checked rows regardless of outcome (editing bindings clears the stamp).
    """
    batch: list[list[tuple[str, str]]] = []
    for variable in variables:
        if len(batch) >= limit:
            break
        contexts = observed.get(variable.id)
        if contexts is None or contexts.highest <= 0:
            continue
        if variable.type_checked_at is not None or not _is_untyped_scan_variable(variable):
            continue
        # No path over this config's columns: the config that has the column
        # checks it.
        if paths := _json_paths_of(variable, json_columns):
            batch.append(paths)
    return [pair for paths in batch for pair in paths]


def _scheduled_tick(config: ScanConfig, *, fallback: timedelta) -> timedelta:
    """Return the config's scheduled interval duration, or ``fallback`` when unset."""
    spec = INTERVALS.get(config.interval or "")
    return spec.delta if spec is not None else fallback


def _rotating_window(
    candidates: Sequence[tuple[str, str]],
    *,
    size: int,
    window_end: datetime,
    tick: timedelta,
) -> list[tuple[str, str]]:
    """Return a deterministic ``size``-wide slice of ``candidates`` that moves by ``size`` each run.

    ``tick`` must be the scheduled interval, so that the ordinal grows by one per run and repeats
    for a retry. The collection window's length varies with the backlog and does not count runs.
    Ordering by ``updated_at`` would pin the slice on paths without values, where it never moves.
    """
    if len(candidates) <= size:
        return list(candidates)
    tick_seconds = max(int(tick.total_seconds()), 1)
    ordinal = int(window_end.timestamp()) // tick_seconds
    start = (ordinal * size) % len(candidates)
    return [candidates[(start + offset) % len(candidates)] for offset in range(size)]


def _formatted_samples(values: Sequence[object]) -> list[str]:
    """Format warehouse sample values via ``format_json_path_value``, deduplicated and capped.

    Uses the same formatter as the replay sampler so identical values never
    trigger false value drift.
    """
    seen: set[str] = set()
    formatted: list[str] = []
    for value in values:
        text = format_json_path_value(value)
        if text in seen:
            continue
        seen.add(text)
        formatted.append(text)
    return formatted[:_SAMPLE_VALUES_PER_PATH]


def _collect_json_path_samples(
    session: Session,
    *,
    adapter: BaseAdapter,
    config: ScanConfig,
    columns: list[ColumnInfo],
    catalog_scan_window: TimeWindow | None,
    time_from_dt: datetime,
    time_to_dt: datetime,
) -> JsonPathSampling:
    """Sample observed values for unfilled JSON-path variables and type backfill.

    Runs once per scheduled job (never on replay), queries columns via
    ``adapter.get_json_path_samples``, and filters to wanted paths. Swallows
    adapter errors (returning attempted counters without stamping backfill).
    """
    json_columns = {column.name for column in columns if _is_json_type(column.type_name)}
    if not json_columns:
        return JsonPathSampling()

    project_id = config.project_id
    branch_id = main_branch_id(session, project_id)
    variables = _branch_variables(session, project_id=project_id, branch_id=branch_id)
    observed = (
        _observed_ranges(session, project_id=project_id, branch_id=branch_id) if variables else {}
    )
    candidates = _unfilled_json_path_candidates(variables, observed, json_columns=json_columns)
    backfill = _type_backfill_candidates(variables, observed, json_columns=json_columns)
    if not candidates and not backfill:
        return JsonPathSampling()

    wanted: dict[str, set[str]] = {}
    for column, path in _rotating_window(
        candidates,
        size=_SAMPLED_PATHS_PER_RUN,
        window_end=time_to_dt,
        tick=_scheduled_tick(config, fallback=time_to_dt - time_from_dt),
    ):
        wanted.setdefault(column, set()).add(path)
    paths_sampled = sum(len(paths) for paths in wanted.values())
    # Backfill paths are sampled for their TYPE only: their contexts are already
    # filled, and their values reaching ``generate_events`` would rewrite
    # observations the unfilled sampler never asked for.
    type_only: dict[str, set[str]] = {}
    for column, path in backfill:
        if path not in wanted.get(column, ()):
            type_only.setdefault(column, set()).add(path)
    # Request whole objects only when an object property is in this run's slice;
    # otherwise every sampled path is a leaf.
    object_tokens = {
        token
        for variable in variables
        if is_object_property(variable)
        for token in VariableIndex.source_tokens_of(variable)
    }
    wants_objects = any(
        f"{column}.{path}" in object_tokens for column, paths in wanted.items() for path in paths
    )

    try:
        discovered = adapter.get_json_path_samples(
            scan_source_query(adapter, config),
            sorted(wanted.keys() | type_only.keys()),
            time_column=config.time_column if catalog_scan_window else None,
            time_from=catalog_scan_window[0] if catalog_scan_window else None,
            time_to=catalog_scan_window[1] if catalog_scan_window else None,
            path_limit=_PATH_DISCOVERY_LIMIT,
            sample_limit=_SAMPLE_VALUES_PER_PATH,
            sample_row_limit=_SAMPLE_ROW_LIMIT,
            **({"include_objects": True} if wants_objects else {}),
        )
    except Exception:
        # Caught here rather than left to the caller because the caller is
        # ``collect_metrics``' single try: an adapter timeout, a column dropped
        # since the last run, or one unaddressable path would otherwise fail the
        # whole ScanJob and stop metrics collection for this config. Observed
        # values are an enrichment — everything below plans correctly without
        # them, and the next tick asks again.
        logger.warning(
            "Observed-value sampling failed for scan config %s; continuing without samples",
            config.id,
            exc_info=True,
        )
        # The counters still report what was attempted: a summary showing paths
        # sampled but none coming back is the signature of a failing adapter, and
        # all-zeros would hide that behind "nothing to do". The backfill is not
        # stamped, so the next run asks about the same variables again.
        return JsonPathSampling(ring_size=len(candidates), paths_sampled=paths_sampled)

    samples: dict[str, dict[str, list[str]]] = {}
    types: dict[str, dict[str, tuple[str, dict[str, Any] | None]]] = {}
    objects: dict[str, dict[str, list[dict[str, Any]]]] = {}
    mixed: dict[str, dict[str, list[tuple[str, dict[str, Any] | None]]]] = {}
    for column, path_samples in discovered.items():
        paths = wanted.get(column, set())
        typed_paths = type_only.get(column, set())
        if not paths and not typed_paths:
            continue
        for path, values in path_samples.items():
            if path not in paths and path not in typed_paths:
                continue
            decoded = (
                [decode_json_path_value(value) for value in values]
                # getattr: test doubles implement the sampler alone.
                if getattr(adapter, "json_path_samples_are_text", False)
                else list(values)
            )
            inferred = infer_property_type(decoded)
            if inferred is not None:
                types.setdefault(column, {})[path] = inferred
            if path not in paths:
                continue
            decoded_objects = [value for value in decoded if isinstance(value, dict)]
            if decoded_objects:
                objects.setdefault(column, {})[path] = decoded_objects
                if inferred is None:
                    others = [v for v in decoded if v is not None and not isinstance(v, dict)]
                    # Others that disagree among themselves are each typed, and
                    # listed scalars first: the sample's order picks nothing.
                    whole = infer_property_type(others)
                    found = [whole] if whole else [infer_property_type([v]) for v in others]
                    by_name = {pair[0]: pair for pair in found if pair is not None}
                    if by_name:
                        mixed.setdefault(column, {})[path] = [
                            by_name[name]
                            for name in sorted(by_name, key=lambda n: (n.endswith("_array"), n))
                        ]
            formatted = _formatted_samples(values)
            if formatted:
                samples.setdefault(column, {})[path] = formatted
    return JsonPathSampling(
        samples=samples,
        types=types,
        objects=objects,
        mixed_objects=mixed,
        ring_size=len(candidates),
        paths_sampled=paths_sampled,
        # Only non-empty formatted lists are stored, so this is exactly "came
        # back with at least one value".
        paths_with_samples=sum(len(column_samples) for column_samples in samples.values()),
        type_checked_paths=frozenset(
            f"{column}.{path}"
            for sent in (wanted, type_only)
            for column, paths in sent.items()
            for path in paths
        ),
    )


def _apply_inferred_types(
    variables: Sequence[Variable],
    types: Mapping[str, Mapping[str, tuple[str, dict[str, Any] | None]]],
) -> int:
    """Apply inferred types once to untyped scan-owned variables and bare object properties.

    Targets ``_is_untyped_scan_variable`` and bare ``OBJECT_PROPERTY_SCHEMA``
    objects only; never overwrites user-chosen or already-inferred types (later
    mismatches become type drift). Returns count updated.
    """
    wanted = {
        token: inferred
        for token, inferred in _by_token(types).items()
        if inferred != ("string", None)
    }
    if not wanted:
        return 0
    typed = _refine_object_properties(variables, wanted)
    for variable in variables:
        if not _is_untyped_scan_variable(variable):
            continue
        inferred = _sampled_as(variable, wanted)
        if inferred is None:
            continue
        variable.variable_type, variable.json_schema = inferred[0], copy.deepcopy(inferred[1])
        typed += 1
    return typed


def _mark_type_checked(variables: Sequence[Variable], tokens: Collection[str]) -> int:
    """Stamp ``type_checked_at`` on untyped scan variables whose paths were sampled.

    Runs after ``_apply_inferred_types`` so text, mixed, or empty paths leave
    future type backfills without modifying type or schema. Returns count stamped.
    """
    now = datetime.now(UTC)
    stamped = 0
    for variable in variables:
        if variable.type_checked_at is not None or not _is_untyped_scan_variable(variable):
            continue
        if any(token in tokens for token in VariableIndex.source_tokens_of(variable)):
            variable.type_checked_at = now
            stamped += 1
    return stamped


def _refine_object_properties(
    variables: Sequence[Variable],
    wanted: Mapping[str, tuple[str, dict[str, Any] | None]],
) -> int:
    """Give each untouched object property the sub-schema its samples show.

    Untouched: ``json`` with exactly the bare object schema, the scan's
    description, not excluded. Once it holds a sub-schema this never runs for
    it again; later samples that disagree are key drift (``type_findings``).
    """
    refined = 0
    for variable in variables:
        if (
            variable.variable_type != "json"
            or variable.json_schema != OBJECT_PROPERTY_SCHEMA
            or variable.description != SCAN_PROVENANCE_DESCRIPTION
            or variable.excluded_from_scans
        ):
            continue
        inferred = _sampled_as(variable, wanted)
        if inferred is None or inferred[1] is None or inferred[1].get("type") != "object":
            continue
        if inferred[1] == OBJECT_PROPERTY_SCHEMA:
            continue
        variable.json_schema = copy.deepcopy(inferred[1])
        refined += 1
    return refined


def _detect_type_drifts(
    session: Session,
    variables: Sequence[Variable],
    *,
    project_id: uuid.UUID,
    scan_config_id: uuid.UUID,
    types: Mapping[str, Mapping[str, tuple[str, dict[str, Any] | None]]],
    objects: Mapping[str, Mapping[str, Sequence[Mapping[str, Any]]]] | None = None,
    mixed_objects: Mapping[str, Mapping[str, Sequence[tuple[str, dict[str, Any] | None]]]]
    | None = None,
) -> int:
    """Record a ``type_change`` for each typed variable its samples contradict.

    Runs after ``_apply_inferred_types``, so a variable typed this very run
    agrees with its samples and is not reported. ``objects`` are the sampled
    objects an object property's key drift is judged on.
    """
    observed = _by_token(types)
    mixed = _by_token(mixed_objects or {})
    if not observed and not mixed:
        return 0
    findings = type_findings(
        variables,
        observed,
        object_samples=_by_token(objects or {}),
        mixed_objects=mixed,
    )
    # Only what ``type_findings`` judges: an agreeing scan counts toward
    # clearing a row, so a variable it skips must not read as agreeing.
    checked = {
        variable.id
        for variable in variables
        if not variable.excluded_from_scans
        and is_typed_by_hand_or_scan(variable)
        and judged_token(variable, observed, mixed) is not None
    }
    return settle_type_findings(
        session,
        project_id=project_id,
        scan_config_id=scan_config_id,
        findings=findings,
        checked=checked,
    )


def _type_sampled_variables(
    session: Session, config: ScanConfig, sampling: JsonPathSampling
) -> JsonPathSampling:
    """Type the sampled variables, stamp them checked, and report type drift.

    In that order: the later steps judge the types the first one wrote.
    """
    if not sampling.type_checked_paths:
        return sampling
    variables = _branch_variables(
        session,
        project_id=config.project_id,
        branch_id=main_branch_id(session, config.project_id),
    )
    return dataclasses.replace(
        sampling,
        variables_typed=_apply_inferred_types(variables, sampling.types),
        variables_type_checked=_mark_type_checked(variables, sampling.type_checked_paths),
        type_drifts_detected=_detect_type_drifts(
            session,
            variables,
            project_id=config.project_id,
            scan_config_id=config.id,
            types=sampling.types,
            objects=sampling.objects,
            mixed_objects=sampling.mixed_objects,
        ),
    )


def _analyses(
    adapter: BaseAdapter,
    config: ScanConfig,
    columns: list[ColumnInfo],
    *,
    group_column: str | None,
    json_value_path_map: dict[str, list[str]],
    window: TimeWindow | None,
    row_limit: int,
) -> dict[str | None, BreakdownAnalysis]:
    """The column analysis per event type name, or one under ``None`` when ungrouped."""
    time_from, time_to = window or (None, None)
    if group_column is None:
        analysis = analyze_cardinality(
            adapter,
            scan_source_query(adapter, config),
            columns,
            threshold=config.cardinality_threshold,
            json_value_paths=json_value_path_map,
            time_column=config.time_column if window else None,
            time_from=time_from,
            time_to=time_to,
            row_limit=row_limit,
        )
        analyses: dict[str | None, BreakdownAnalysis] = {None: analysis}
        subject = "The scan query reached the"
    else:
        group_values, grouped = analyze_cardinality_grouped(
            adapter,
            scan_source_query(adapter, config),
            columns,
            group_column=group_column,
            threshold=config.cardinality_threshold,
            json_value_paths=json_value_path_map,
            time_column=config.time_column if window else None,
            time_from=time_from,
            time_to=time_to,
            row_limit=row_limit,
        )
        analyses = {name: grouped[name] for name in group_values}
        subject = "Grouped scan query reached"
        logger.info(f"Grouped scan: {len(group_values)} groups for {group_column!r}")
    if any(getattr(analysis, "row_limit_reached", False) for analysis in analyses.values()):
        # CollectionError, not ValueError: the message names the setting to change,
        # and user_facing_error only surfaces CollectionError verbatim.
        msg = (
            f"{subject} configured row limit "
            f"({row_limit}); increase scan_row_limit to avoid partial generation"
        )
        raise CollectionError(msg)
    return analyses


def _planned_event_type(
    session: Session, config: ScanConfig, name: str | None, *, branch_id: uuid.UUID | None
) -> EventType | None:
    """The event type as the plan has it before this sync touches it.

    By ``name`` for a group, where ``None`` means the plan has no such type yet;
    without one, the type the config chose, which must exist.
    """
    if name is None:
        event_type = session.get(EventType, config.event_type_id)
        if event_type is None:
            msg = f"EventType {config.event_type_id} not found"
            raise ValueError(msg)
        return event_type
    # Catalog sync targets the main plan; a working branch deep-copies
    # event types under the same names, so the lookup is branch-scoped.
    return session.execute(
        select(EventType).where(
            EventType.project_id == config.project_id,
            EventType.branch_id == branch_id,
            EventType.name == name,
        )
    ).scalar_one_or_none()


def sync_catalog(
    session: Session,
    *,
    adapter: BaseAdapter,
    config: ScanConfig,
    columns: list[ColumnInfo],
    skip_cols: set[str],
    json_value_path_map: dict[str, list[str]],
    scan_row_limit: int,
    metrics_row_limit: int,
    time_from_dt: datetime,
    time_to_dt: datetime,
    catalog_scan_window: TimeWindow | None,
    is_replay: bool,
    record_field_observations: bool = True,
) -> CatalogSyncResult:
    """Sync the catalog for a live collection, or load existing event mappings on replay.

    Pass ``record_field_observations=False`` when reading a narrow fallback
    window instead of ``scan_lookback_hours`` so per-field value distributions
    from full scans are not overwritten.
    """
    out = CatalogSyncResult()
    # Sample JSON paths once config-wide (not per group) before ``generate_events``:
    # ``get_json_path_samples`` has no group filter, per-group sampling would
    # multiply cost without converging on groups lacking a path, and variables
    # are already shared on ``(project, branch, source_name)``. Trade-off: values
    # are config-wide examples (marked ``high`` in ``plan_column_meta``), and
    # ``allowed_values`` drift may attribute a real config value to another group.
    if not is_replay:
        out.json_path_sampling = _collect_json_path_samples(
            session,
            adapter=adapter,
            config=config,
            columns=columns,
            catalog_scan_window=catalog_scan_window,
            time_from_dt=time_from_dt,
            time_to_dt=time_to_dt,
        )
        out.json_path_sampling = _type_sampled_variables(session, config, out.json_path_sampling)
    json_path_samples: dict[str, dict[str, list[str]]] = out.json_path_sampling.samples

    if not is_replay and is_event_properties_preset(config.setup_preset):
        # The preset's event type and its two fields; the single-type branch
        # below then runs as for any other config.
        ensure_preset_event_type(session, config, columns)
    # After the preset, which may have just set the Event type; see
    # ``scan_naming`` for why a chosen Event type beats a leftover column.
    group_column = scan_group_column(config)

    if is_replay:
        out.gen_results, out.single_result = _load_existing_generation_results(
            session,
            config=config,
            columns=columns,
        )
        replay_event_mappings = sum(
            len(result.events_by_name) for result in out.gen_results.values()
        )
        if out.single_result is not None:
            replay_event_mappings += len(out.single_result.events_by_name)
        logger.info(
            "Metrics replay: skipped catalog sync and loaded %s existing event mapping(s)",
            replay_event_mappings,
        )
    elif group_column is None and config.event_type_id is None:
        # CollectionError, like run_scan's: anything else reaches the run report as
        # "Scan failed due to an internal error." instead of the setting to fix.
        raise CollectionError(NO_EVENT_NAMING_MSG)
    else:
        analyses = _analyses(
            adapter,
            config,
            columns,
            group_column=group_column,
            json_value_path_map=json_value_path_map,
            window=catalog_scan_window,
            row_limit=scan_row_limit,
        )
        plan_branch = main_branch_id(session, config.project_id)
        for group_value, analysis in analyses.items():
            event_type = _planned_event_type(session, config, group_value, branch_id=plan_branch)
            _detect_event_type_drift(
                session,
                existing_event_type=event_type,
                columns=columns,
                skip_columns=skip_cols,
                scan_config_id=config.id,
                cardinality_results=getattr(analysis, "results", None),
            )
            contracts = _detect_field_contract_violations(
                session,
                adapter=adapter,
                event_type=event_type,
                base_query=scan_source_query(adapter, config),
                columns=columns,
                skip_columns=skip_cols,
                scan_config_id=config.id,
                time_column=config.time_column,
                time_from=time_from_dt,
                time_to=time_to_dt,
                group_column=group_column,
                group_value=group_value,
                limit=metrics_row_limit,
            )
            out.contract_violations_detected += contracts.violations_detected
            out.contract_checks_failed += contracts.checks_failed
            out.contract_expectations_skipped += contracts.expectations_skipped
            if group_value is not None:
                # After the drift check, which compares the plan as it was.
                event_type = ensure_event_type_with_fields(
                    session, config.project_id, group_value, columns, skip_cols
                )
            assert event_type is not None
            result = generate_events(
                session,
                config.project_id,
                event_type.id,
                analysis,
                {fd.name: fd for fd in event_type.field_definitions},
                cardinality_threshold=config.cardinality_threshold,
                event_type_column=config.event_type_column,
                time_column=config.time_column,
                event_name_format=config.event_name_format,
                event_group_rules=config.event_group_rules,
                # The same set that kept these columns from getting a
                # FieldDefinition above, so the generator does not then report
                # their absence as a plan gap.
                reserved_columns=skip_cols,
                # Stamps provenance on the variable value drifts this generates.
                # Alert dispatch filters drifts by scan config, so an unstamped
                # row is detected but can never be alerted on.
                scan_config_id=config.id,
                json_path_samples=json_path_samples,
                record_observations=record_field_observations,
                # ``is not False``: an unflushed config still holds None.
                create_events=config.auto_create_events is not False,
            )
            if group_value is None:
                out.single_result = result
            else:
                out.gen_results[group_value] = result
            logger.info(
                f"Catalog sync {group_value or 'single event type'!r}: "
                f"{result.events_created} created, {result.events_skipped} updated"
            )

    if is_replay:
        out.replay_branch_id = main_branch_id(session, config.project_id)
        if out.single_result:
            out.replay_events.extend(out.single_result.events_by_name.values())
        # A scan with no history at all has nothing to narrow by.
        for generation_result in (groups_in_scan(out.gen_results) or out.gen_results).values():
            out.replay_events.extend(generation_result.events_by_name.values())
        out.replay_variables_by_token = _build_variable_lookup(
            session,
            project_id=config.project_id,
            branch_id=out.replay_branch_id,
        )

    return out
