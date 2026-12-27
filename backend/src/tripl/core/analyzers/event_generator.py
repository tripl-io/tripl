"""Persist catalog events, variables, and observed contexts from a breakdown analysis.

Companion modules:
- ``event_plan``: pure planning and ``name_row``, shared with dry runs and collector.
- ``_event_identity``: scan-identity ordering, adoption, and race-safe insert.
- ``_event_generator_lock``: per-project advisory lock for catalog writers.
- ``_event_generator_variables``: variable index, creation, and context sync.
- ``_event_generator_merge``: group rules and Apply-groups merging.

This module handles only the ``Session``-backed materialization of ``plan_events``.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tripl.core import plan_scope
from tripl.core.analyzers._event_field_observations import (
    ValuesSeen,
    record_field_observations,
    tally_value,
)
from tripl.core.analyzers._event_generator_lock import lock_project_catalog
from tripl.core.analyzers._event_generator_variables import (
    PendingVariableContexts,
    authored_token_observations,
    build_variable_index,
    ensure_variable,
    normalize_variable_tokens,
    record_variable_contexts,
    sync_variable_contexts,
    without_sensitive_fields,
)
from tripl.core.analyzers._event_identity import (
    index_events_by_identity,
    insert_event_claiming_identity,
    scan_identity_winner_order,
)
from tripl.core.analyzers._json_object_properties import documented_json_paths
from tripl.core.analyzers._json_property_union import fold_json_properties
from tripl.core.analyzers._variable_value_drift import detect_variable_value_drifts
from tripl.core.analyzers.cardinality import BreakdownAnalysis
from tripl.core.analyzers.event_plan import DEFAULT_MAX_EVENTS, PlannedEvent, plan_events
from tripl.core.name_template import variable_tokens
from tripl.core.property_drift import detect_event_property_drifts
from tripl.models.event import Event, EventStatus
from tripl.models.event_field_value import EventFieldValue
from tripl.models.field_definition import FieldDefinition

logger = logging.getLogger(__name__)


@dataclass
class GenerationResult:
    event_type_id: uuid.UUID | None = None
    events_created: int = 0
    events_skipped: int = 0
    events_grouped: int = 0
    # Identities the warehouse sent that no catalog event answers to, left out
    # of the catalog because the scan config sends unplanned events to the
    # reconciliation inbox instead (``ScanConfig.auto_create_events`` off). The
    # metrics collection files them there as shadow candidates.
    events_left_unplanned: int = 0
    variables_created: int = 0
    # VariableValue rows this run left holding a non-empty values list that is
    # new or changed; a row restored byte-for-byte does not count. Pinned
    # contract: the scan task publishes it in ``result_summary`` under
    # ``variable_values_written`` — do not rename.
    variable_values_written: int = 0
    columns_analyzed: int = 0
    details: list[str] = field(default_factory=list)
    col_meta: dict[str, dict[str, Any]] = field(default_factory=dict)
    events_by_name: dict[str, Event] = field(default_factory=dict)
    # Scan identities of ARCHIVED events, deliberately kept out of
    # ``events_by_name`` so nothing collects metrics for them. The collector
    # still needs them by name to tell "put away" apart from "never planned":
    # without this an archived identity misses ``events_by_name``, is filed as a
    # shadow candidate, and its volume lands in the coverage denominator but not
    # the numerator — so archiving a busy event tanks coverage.
    archived_identities: set[str] = field(default_factory=set)
    snapshot: dict[str, Any] | None = None


def generate_events(
    session: Session,
    project_id: uuid.UUID,
    event_type_id: uuid.UUID,
    analysis: BreakdownAnalysis,
    field_definitions: dict[str, FieldDefinition],
    cardinality_threshold: int = 100,
    event_type_column: str | None = None,
    time_column: str | None = None,
    event_name_format: str | None = None,
    event_group_rules: Sequence[Mapping[str, object]] | None = None,
    reserved_columns: Collection[str] | None = None,
    max_events: int = DEFAULT_MAX_EVENTS,
    scan_config_id: uuid.UUID | None = None,
    json_path_samples: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
    record_observations: bool = True,
    create_events: bool = True,
) -> GenerationResult:
    """Materialize ``event_plan.plan_events`` into ``Event``, field values, and variables.

    ``json_path_samples`` supplies adapter-sampled JSON-path values. Set
    ``record_observations=False`` on narrow ticks to keep full-scan distributions,
    and ``create_events=False`` to leave unknown identities for reconciliation.
    """
    result = GenerationResult()
    lock_project_catalog(session, project_id)
    # The scan writes to the project's main branch (Variable inserts default
    # ``branch_id`` to it); resolve it once so variable existence checks are
    # scoped to the same branch (see ``ensure_variable``). Variable uniqueness
    # is per branch, so a working branch may hold a same-named row; an unscoped
    # lookup would find both and raise ``MultipleResultsFound``.
    main_branch_id = plan_scope.main_branch_id(session, project_id)
    # One token-to-variable index for the whole run: adoption, context
    # attribution, and token normalization all resolve through it.
    variable_index = build_variable_index(session, project_id=project_id, branch_id=main_branch_id)

    plan = plan_events(
        analysis,
        {name: fd.id for name, fd in field_definitions.items()},
        cardinality_threshold=cardinality_threshold,
        event_type_column=event_type_column,
        time_column=time_column,
        event_name_format=event_name_format,
        event_group_rules=event_group_rules,
        reserved_columns=reserved_columns,
        json_path_samples=json_path_samples,
        # Nested objects fold into one property each; user-documented dotted
        # properties keep their own paths in templates.
        documented_json_paths=documented_json_paths(
            session, project_id=project_id, index=variable_index
        ),
        # Deliberately uncapped. ``max_events`` bounds the events this function
        # CREATES; the planner can only bound distinct names, and a re-scan whose
        # names all exist already creates none of them. Capping in the planner
        # would silently stop refreshing field values on row 10001 of a scan that
        # creates nothing at all. The dry-run, which has no such distinction,
        # passes the cap to the planner instead.
    )
    result.details.extend(plan.details)
    result.columns_analyzed = plan.columns_analyzed

    # Load existing events for dedup. Key on the stable scan identity (``source_name``),
    # NOT the display ``name`` — users may rename ``name`` freely, and matching on it would
    # make the next scan recreate the renamed event as a duplicate. ``source_name`` is the
    # name derived from the event-name columns at scan time; it never changes on rename.
    existing_events_query = select(Event).where(
        Event.project_id == project_id,
        Event.event_type_id == event_type_id,
    )
    if main_branch_id is not None:
        existing_events_query = existing_events_query.where(Event.branch_id == main_branch_id)
    # ``uq_event_scan_identity`` enforces one row per identity; winner order
    # chooses which NULL-identity row adopts a shared display name.
    existing_events_list = (
        session.execute(existing_events_query.order_by(*scan_identity_winner_order()))
        .scalars()
        .all()
    )
    existing_by_identity = index_events_by_identity(existing_events_list)

    variables_needed = plan.variables_needed
    if not create_events:
        # Mint variables only for non-archived events that will store the token;
        # unplanned or archived identities cannot store tokens, so minting them
        # would churn create/retire cycles on every tick.
        kept_tokens = {
            token
            for planned in plan.events
            if (holder := existing_by_identity.get(planned.name)) is not None
            and holder.status != EventStatus.archived
            for _, _, value in planned.field_values
            for token in variable_tokens(value)
        }
        variables_needed = [need for need in variables_needed if need.name in kept_tokens]

    # Keep first-seen order: ``ensure_variable`` creates a variable with the first
    # type it is asked for and registers it on the index.
    for need in variables_needed:
        result.variables_created += ensure_variable(
            session,
            project_id,
            need.name,
            need.inferred_type,
            branch_id=main_branch_id,
            index=variable_index,
            json_schema=need.json_schema,
        )
    col_meta = plan.col_meta
    if not col_meta:
        return result

    next_event_order = session.execute(
        select(func.max(Event.order)).where(Event.project_id == project_id)
    ).scalar_one()
    next_event_order = 0 if next_event_order is None else int(next_event_order) + 1
    logger.info(f"Loaded {len(existing_by_identity)} existing events for dedup")
    variable_contexts: PendingVariableContexts = {}
    # ``(event_id, field_definition_id)`` pairs whose stored value this run
    # actually rewrote. Only those can invalidate an existing variable context.
    rewritten_fields: set[tuple[uuid.UUID, uuid.UUID]] = set()

    # Distinct values and summed row counts per ``(event_identity, column)``;
    # multiple values mean rows collapsed and ``record_field_observations`` keeps them.
    values_seen: ValuesSeen = {}
    # Mapping of event id to {field_id: values_seen_key} for written events only
    # (archived events and those past ``max_events`` stay untouched).
    observed_fields: dict[uuid.UUID, dict[uuid.UUID, tuple[str, str]]] = {}

    # Merge each identity's rows into a JSON key union with per-key presence rates.
    ordered, presence = fold_json_properties(
        _rows_most_frequent_last(plan.events),
        [column for column, meta in col_meta.items() if meta.get("is_json")],
    )

    # Events this run recorded contexts for, among those whose presence was
    # measured: the only ones whose ABSENT paths mean "not carried". An archived
    # event and one past the ``max_events`` break get no contexts at all.
    measured_events: set[uuid.UUID] = set()
    # Identities left out of the catalog because ``create_events`` is off.
    left_unplanned: set[str] = set()

    # Materialise the plan — one planned entry per breakdown row.
    for planned in ordered:
        if result.events_created >= max_events:
            result.details.append(f"Reached max_events limit ({max_events})")
            # No partial tally can reach ``record_field_observations`` from
            # here: the counter moves only when a row creates an event, so an
            # identity cut mid-way is one its own first row just created — a
            # fresh id with no stored row, and a one-value tally that writes
            # none. Existing events past this row never enter
            # ``observed_fields``, so theirs are left alone.
            break

        event_name = planned.name
        if planned.matched_rule_name is not None:
            result.events_grouped += 1

        # Rewrite raw path tokens to the bound variables' display names AFTER
        # the event name is built: event identity (source_name) must stay keyed
        # on raw tokens so bindings/renames don't duplicate existing events.
        # This is also why it is not in ``plan_events`` — it needs the session's
        # variable index, and nothing about the name depends on it.
        field_values = [
            (fd_id, col_name, normalize_variable_tokens(value, variable_index))
            for fd_id, col_name, value in planned.field_values
        ]
        for _, col_name, value in field_values:
            tally_value(values_seen, (event_name, col_name), value, planned.row_count)
        field_keys = {fd_id: (event_name, col_name) for fd_id, col_name, _ in field_values}

        existing = existing_by_identity.get(event_name)
        if existing is None and not create_events:
            # Counted once per identity: one identity spans several rows.
            if event_name not in left_unplanned:
                left_unplanned.add(event_name)
                result.events_left_unplanned += 1
            continue
        if existing is None:
            event, created = insert_event_claiming_identity(
                session,
                Event(
                    id=uuid.uuid4(),
                    project_id=project_id,
                    event_type_id=event_type_id,
                    name=event_name,
                    source_name=event_name,
                    description="Auto-generated from data source scan",
                    order=next_event_order,
                    status="in_review",
                ),
            )
            if created:
                next_event_order += 1
                rewritten_fields |= _upsert_field_values(event, field_values)
                observed_fields.setdefault(event.id, {}).update(field_keys)
                record_variable_contexts(
                    variable_contexts,
                    event=event,
                    field_values=field_values,
                    col_meta=col_meta,
                    index=variable_index,
                    presence=presence.get(planned.name),
                )
                if planned.name in presence:
                    measured_events.add(event.id)
                existing_by_identity[event_name] = event
                result.events_created += 1
                continue
            # Lost the race: another writer claimed this identity after the load
            # above. The holder is the row every later run routes to, so from
            # here it is an existing event — it takes this row's values and
            # contexts and counts as skipped, and the order number it did not
            # consume stays free for the next creation.
            existing = event
            existing_by_identity[event_name] = existing

        if existing.status == EventStatus.archived:
            # Archiving means "put it away", so an archived row is frozen:
            # a scan must not rewrite its field values or re-observe its
            # variable contexts just because the identity still arrives.
            # Counted as skipped like any other already-known identity, so
            # the run summary keeps reconciling against the plan.
            result.events_skipped += 1
            continue
        # Update field values on existing event
        rewritten_fields |= _upsert_field_values(existing, field_values)
        observed_fields.setdefault(existing.id, {}).update(field_keys)
        record_variable_contexts(
            variable_contexts,
            event=existing,
            field_values=field_values,
            col_meta=col_meta,
            index=variable_index,
            presence=presence.get(planned.name),
        )
        if planned.name in presence:
            measured_events.add(existing.id)
        result.events_skipped += 1

    # Report fields where collapsing rows carried multiple distinct values.
    collapsed = sorted(
        (
            (event_name, col_name, len(values))
            for (event_name, col_name), values in values_seen.items()
            if len(values) > 1
        ),
        key=lambda item: (-item[2], item[0], item[1]),
    )
    if collapsed:
        sample = "; ".join(
            f"{event_name}.{col_name} ({count} values)"
            for event_name, col_name, count in collapsed[:3]
        )
        more = "" if len(collapsed) <= 3 else f", and {len(collapsed) - 3} more"
        result.details.append(
            f"{len(collapsed)} field(s) saw more than one value across collapsing rows; "
            f"the busiest row won: {sample}{more}"
        )

    if record_observations:
        record_field_observations(
            session,
            project_id=project_id,
            scan_config_id=scan_config_id,
            observed_fields=observed_fields,
            values_seen=values_seen,
        )
    result.variable_values_written = sync_variable_contexts(
        session,
        project_id=project_id,
        branch_id=main_branch_id,
        contexts=variable_contexts,
        rewritten_fields=rewritten_fields,
        # Read off the same index the run adopted and normalized through, so
        # "excluded" means one thing for the whole run.
        excluded_variable_ids=variable_index.excluded_ids(),
        cardinality_threshold=cardinality_threshold,
    )
    definitions_by_id = {fd.id: fd for fd in field_definitions.values()}
    authored_observations = authored_token_observations(
        events=existing_by_identity.values(),
        observed_fields=observed_fields,
        values_seen=values_seen,
        index=variable_index,
        cardinality_threshold=cardinality_threshold,
        field_definitions=definitions_by_id,
    )
    detect_variable_value_drifts(
        session,
        project_id=project_id,
        branch_id=main_branch_id,
        scan_config_id=scan_config_id,
        # The planner's contexts win a shared key: their evidence is the variable
        # detector's, which covers the high-cardinality case properly. Neither
        # side's sensitive fields reach a drift row.
        contexts=without_sensitive_fields(
            {**authored_observations, **variable_contexts}, definitions_by_id
        ),
    )
    detect_event_property_drifts(
        session,
        project_id=project_id,
        branch_id=main_branch_id,
        scan_config_id=scan_config_id,
        contexts=variable_contexts,
        measured_events=measured_events,
        json_columns=[column for column, meta in col_meta.items() if meta.get("is_json")],
    )
    session.flush()
    if result.events_skipped:
        logger.info(f"Skipped {result.events_skipped} existing events (field values updated)")
    result.col_meta = col_meta
    result.event_type_id = event_type_id
    # Keyed by scan identity, which metric collection derives from each row, so
    # renamed events still match. Archived events are left out so that no metrics
    # or alerts are produced for them. Their identities are returned separately:
    # the collector would otherwise file them as unplanned events.
    result.events_by_name = {
        k: v for k, v in existing_by_identity.items() if v.status != EventStatus.archived
    }
    result.archived_identities = {
        k for k, v in existing_by_identity.items() if v.status == EventStatus.archived
    }
    return result


def _rows_most_frequent_last(events: Sequence[PlannedEvent]) -> list[PlannedEvent]:
    """Order planned rows so the busiest row of each identity is written last.

    Adapters return rows ``ORDER BY _cnt DESC``, while ``_upsert_field_values``
    is last-write-wins. Preserves identity first-appearance order while sorting
    rows within each identity ascending by ``row_count`` (``None`` first).
    """
    first_seen: dict[str, int] = {}
    for planned in events:
        first_seen.setdefault(planned.name, len(first_seen))
    return sorted(
        events,
        key=lambda planned: (
            first_seen[planned.name],
            -1 if planned.row_count is None else planned.row_count,
        ),
    )


def _upsert_field_values(
    event: Event,
    field_values: Sequence[tuple[uuid.UUID, str, str]],
) -> set[tuple[uuid.UUID, uuid.UUID]]:
    """Upsert field values via ``event.field_values`` and return changed ``(event, field)`` pairs.

    Avoids bare ``session.add`` so collapsing rows deduplicate in memory instead
    of violating ``uq_event_field_value_event_field``. Skips authored/unchanged
    values; returned pairs scope stale-context deletion in ``sync_variable_contexts``.
    """
    rewritten: set[tuple[uuid.UUID, uuid.UUID]] = set()
    fv_by_fd = {fv.field_definition_id: fv for fv in event.field_values}
    for fd_id, _, value in field_values:
        existing_fv = fv_by_fd.get(fd_id)
        if existing_fv is not None:
            if not existing_fv.is_authored and existing_fv.value != value:
                existing_fv.value = value
                rewritten.add((event.id, fd_id))
            continue
        new_fv = EventFieldValue(
            id=uuid.uuid4(),
            event_id=event.id,
            field_definition_id=fd_id,
            value=value,
            is_authored=False,
        )
        event.field_values.append(new_fv)
        fv_by_fd[fd_id] = new_fv
        rewritten.add((event.id, fd_id))
    return rewritten
