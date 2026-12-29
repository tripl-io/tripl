"""Event grouping rules, merge logic, and metric-row consolidation."""

from __future__ import annotations

import math
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from tripl.core import safe_regex
from tripl.core.analyzers._event_generator_lock import lock_project_catalog
from tripl.core.analyzers._event_generator_merge_refs import move_dangling_event_references
from tripl.core.analyzers._event_generator_variables import (
    ContextFacts,
    VariableIndex,
)
from tripl.core.analyzers._event_identity import (
    index_events_by_identity,
    insert_event_claiming_identity,
    scan_identity_winner_order,
)
from tripl.core.drift_ownership import (
    PROPERTY_DRIFT_SCANS,
    VALUE_DRIFT_SCANS,
    absorb_drift_scans,
    merge_observed_values,
)
from tripl.models.alert_delivery_item import AlertDeliveryItem, trim_scope_name
from tripl.models.domain_enums import FieldDefinitionType
from tripl.models.event import Event
from tripl.models.event import EventStatus as _ES
from tripl.models.event import event_status_rank as _rank
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_metric import EventMetric
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.event_photo import EventPhoto
from tripl.models.event_photo_comment import EventPhotoComment
from tripl.models.field_definition import FieldDefinition
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_baseline import MetricBaseline
from tripl.models.metric_breakdown_anomaly import MetricBreakdownAnomaly
from tripl.models.property_drift import PropertyDrift
from tripl.models.schema_drift import SCHEMA_DRIFT_STATUS_ACCEPTED
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.models.variable_value import VariableValue
from tripl.models.variable_value_drift import VariableValueDrift

# Mirrors ``ScanConfig.cardinality_threshold``'s column default and
# ``generate_events``' own, so a caller that does not know the config's value
# folds contexts as one passing 100 would. A fallback, never a preference: a
# caller holding a ``ScanConfig`` should pass ``config.cardinality_threshold``.
DEFAULT_CARDINALITY_THRESHOLD = 100

# Retired statuses are excluded from merge progression: merging never moves a
# survivor into or out of ``deprecated``/``archived``. ``event_status_rank``
# ranks retired states above ``live`` for ticket sync, so keep them partitioned here.
_RETIRED_STATUSES = frozenset({_ES.deprecated.value, _ES.archived.value})

# Non-retired progression statuses, totally ordered by ``event_status_rank``
# (draft 0 < in_review 1 < ready_for_dev 2 < implemented 3 < live 4). Taking the
# max over this band while treating retired members as no-ops makes merging
# commutative regardless of loop order.
_PROGRESSION_STATUSES = frozenset(status.value for status in _ES) - _RETIRED_STATUSES

# Where an auto-generated group row starts: the same place ``generate_events``
# starts every scan-minted event, and the floor under the fold above.
_MINTED_GROUP_STATUS = _ES.in_review


@dataclass(frozen=True)
class EventGroupMatch:
    event_name: str
    field_value_overrides: dict[str, str] = field(default_factory=dict)
    matched_rule_name: str | None = None


def format_value(raw_val: object) -> str:
    """Format a value for display, showing ints without decimal point."""
    if raw_val is None:
        return ""
    if isinstance(raw_val, float) and raw_val.is_integer():
        return str(int(raw_val))
    return str(raw_val)


def group_rule_guard() -> safe_regex.PatternGuard:
    """A guard for one pass of the group rules over a scan's rows.

    Only a timeout gives a condition up, never time used in total: a pattern
    that runs fast on every row of a large scan must keep grouping all of them,
    or the rows past some point would land as separate events.
    """
    return safe_regex.PatternGuard(budget_seconds=math.inf)


def _group_name(rule: Mapping[str, object]) -> str:
    """The identity a rule gives the events it groups; empty for an unnamed rule."""
    name = str(rule.get("name", "")).strip()
    return name if len(name) <= 500 else name[:497] + "..."


def apply_event_group_rules(
    event_name: str,
    values_by_field: Mapping[str, object],
    event_group_rules: Sequence[Mapping[str, object]] | None,
    *,
    guard: safe_regex.PatternGuard | None = None,
) -> EventGroupMatch:
    """Return the grouped event name for the first matching scan group rule.

    A caller applying the rules to many rows passes one ``guard``
    (:func:`group_rule_guard`) so a condition pattern that timed out on one row
    is not run again for the rest of them.
    """
    if not event_group_rules:
        return EventGroupMatch(event_name=event_name)

    for rule in event_group_rules:
        group_name = _group_name(rule)
        raw_conditions = rule.get("conditions")
        if not group_name or not isinstance(raw_conditions, list):
            continue

        condition_results: list[tuple[str, str, bool]] = []
        for raw_condition in raw_conditions:
            if not isinstance(raw_condition, Mapping):
                continue
            field_name = str(raw_condition.get("field", "")).strip()
            pattern = str(raw_condition.get("pattern", "")).strip()
            if not field_name or not pattern:
                continue
            try:
                # DOTALL so ``.`` spans newlines: some event values carry multi-line
                # free text (e.g. a pasted notification body), and ``^...$`` anchored
                # patterns must still match those against the whole value.
                compiled = safe_regex.compile_pattern(pattern, re.DOTALL)
            except safe_regex.PatternError:
                continue
            # The value comes from the warehouse; a pattern that cannot decide on
            # it in time does not group the event, rather than holding the scan.
            matched = bool(
                (guard if guard is not None else group_rule_guard()).search(
                    compiled, format_value(values_by_field.get(field_name))
                )
            )
            condition_results.append((field_name, pattern, matched))

        if not condition_results:
            continue

        logic = str(rule.get("condition_logic", "all")).strip().lower()
        if logic == "any":
            rule_matched = any(matched for _, _, matched in condition_results)
        else:
            rule_matched = all(matched for _, _, matched in condition_results)

        if not rule_matched:
            continue

        # Keep each condition's exact key without shortening dotted names:
        # ClickHouse Nested fields (``params.key``) match directly, while JSON
        # path keys (``payload.action``) stay inert instead of overwriting the
        # ``payload`` JSON template and stripping its ``${...}`` tokens. Exclude
        # both identity pseudo-columns (``__event_name`` and ``event_name``).
        overrides = {
            field_name: f"/{pattern}/"
            for field_name, pattern, matched in condition_results
            if matched and field_name not in {"__event_name", "event_name"}
        }
        return EventGroupMatch(
            event_name=group_name,
            field_value_overrides=overrides,
            matched_rule_name=group_name,
        )

    return EventGroupMatch(event_name=event_name)


def merge_existing_events_for_group_rules(
    session: Session,
    *,
    project_id: uuid.UUID,
    event_type_ids: Sequence[uuid.UUID],
    event_group_rules: Sequence[Mapping[str, object]] | None,
    cardinality_threshold: int = DEFAULT_CARDINALITY_THRESHOLD,
) -> int:
    """Apply scan group rules to already-created catalog events.

    The only thing that merges events: a scan names incoming rows by the rules
    but leaves the rows the catalog already holds alone. ``cardinality_threshold``
    reaches only the fold that combines two variable contexts.
    """
    if not event_group_rules:
        return 0

    lock_project_catalog(session, project_id)

    total_merged = 0
    next_event_order = session.execute(
        select(func.max(Event.order)).where(Event.project_id == project_id)
    ).scalar_one()
    next_event_order = 0 if next_event_order is None else int(next_event_order) + 1

    for event_type_id in event_type_ids:
        field_definitions = {
            field_definition.name: field_definition
            for field_definition in session.execute(
                select(FieldDefinition).where(FieldDefinition.event_type_id == event_type_id)
            )
            .scalars()
            .all()
        }
        if not field_definitions:
            continue

        # Winner order decides which NULL-identity row adopts a shared name, and
        # must match ``generate_events``. ``index_events_by_identity`` adopts only
        # one row per name, which keeps ``uq_event_scan_identity`` satisfied.
        existing_events = (
            session.execute(
                select(Event)
                .where(
                    Event.project_id == project_id,
                    Event.event_type_id == event_type_id,
                )
                .order_by(*scan_identity_winner_order())
            )
            .scalars()
            .all()
        )
        existing_by_identity = index_events_by_identity(existing_events)

        total_merged += _merge_existing_grouped_events(
            session,
            project_id=project_id,
            event_type_id=event_type_id,
            existing_by_identity=existing_by_identity,
            event_group_rules=event_group_rules,
            field_definitions=field_definitions,
            next_event_order=next_event_order,
            cardinality_threshold=cardinality_threshold,
        )
        next_event_order = session.execute(
            select(func.max(Event.order)).where(Event.project_id == project_id)
        ).scalar_one()
        next_event_order = 0 if next_event_order is None else int(next_event_order) + 1

    session.flush()
    return total_merged


def _merge_existing_grouped_events(
    session: Session,
    *,
    project_id: uuid.UUID,
    event_type_id: uuid.UUID,
    existing_by_identity: dict[str, Event],
    event_group_rules: Sequence[Mapping[str, object]],
    field_definitions: dict[str, FieldDefinition],
    next_event_order: int,
    cardinality_threshold: int,
) -> int:
    """Merge every event a group rule claims into the event that rule names."""
    field_name_by_id = {fd.id: name for name, fd in field_definitions.items()}
    # Same rule as ``plan_events``: an override never lands on a
    # JSON field, whose stored value is the template naming every path variable.
    json_field_names = {
        name for name, fd in field_definitions.items() if fd.field_type == FieldDefinitionType.json
    }
    group_names = {name for rule in event_group_rules if (name := _group_name(rule))}
    merged = 0
    guard = group_rule_guard()

    for identity, source in list(existing_by_identity.items()):
        if identity in group_names:
            # Already a group. Its stored values are the group name and the
            # ``/pattern/`` overrides, not warehouse values, so a broader rule
            # further down would claim it.
            continue
        if source.project_id != project_id or source.event_type_id != event_type_id:
            continue
        if _is_archived(source):
            # Archiving means "put it away". Grouping an archived row rewrites it
            # and then DELETES it in ``_merge_event_into_group``, destroying plan
            # history the user chose to retire rather than drop.
            continue
        values = _event_values_for_group_matching(source, field_name_by_id)
        match = apply_event_group_rules(identity, values, event_group_rules, guard=guard)
        if match.matched_rule_name is None:
            continue

        target = existing_by_identity.get(match.event_name)
        if target is None:
            # On a lost race this is the row another writer just minted under
            # the group name: the source is merged into it like any existing
            # target, its field values are not copied, and no order number is
            # consumed.
            target, created = _create_group_event_from_source(
                session,
                source=source,
                group_name=match.event_name,
                field_name_by_id=field_name_by_id,
                field_value_overrides={
                    key: literal
                    for key, literal in match.field_value_overrides.items()
                    if key not in json_field_names
                },
                order=next_event_order,
            )
            if created:
                next_event_order += 1
            existing_by_identity[match.event_name] = target
        if _is_archived(target):
            # Never merge a live event into an archived group target: deleting
            # the source would destroy live catalog history. Incoming traffic
            # still resolves to the group name via ``event_plan.name_row``.
            continue

        if target.id == source.id:
            continue

        _merge_event_into_group(
            session,
            source=source,
            target=target,
            cardinality_threshold=cardinality_threshold,
        )
        for key, event in list(existing_by_identity.items()):
            if event.id == source.id:
                del existing_by_identity[key]
        merged += 1

    return merged


def _is_archived(event: Event) -> bool:
    """Whether ``event`` is in the terminal, frozen archived state."""
    return event.status == _ES.archived.value


def _event_values_for_group_matching(
    event: Event,
    field_name_by_id: dict[uuid.UUID, str],
) -> dict[str, str]:
    identity = event.source_name or event.name
    values = {"__event_name": identity, "event_name": identity}
    for fv in event.field_values:
        field_name = field_name_by_id.get(fv.field_definition_id)
        if field_name:
            values[field_name] = fv.value
    return values


def _create_group_event_from_source(
    session: Session,
    *,
    source: Event,
    group_name: str,
    field_name_by_id: dict[uuid.UUID, str],
    field_value_overrides: dict[str, str],
    order: int,
) -> tuple[Event, bool]:
    """Mint the group event ``source`` is folded into; return ``(row, created)``.

    When another writer claims ``group_name`` concurrently, returns
    ``(holder, False)`` without copying ``source``'s field values onto it.
    """
    target, created = insert_event_claiming_identity(
        session,
        Event(
            id=uuid.uuid4(),
            project_id=source.project_id,
            branch_id=source.branch_id,
            event_type_id=source.event_type_id,
            name=group_name,
            source_name=group_name,
            description="Auto-generated event group from data source scan",
            order=order,
            # Always start at ``in_review`` (not ``source.status``) so the fold
            # in ``_merge_event_into_group`` is deterministic and never mints a
            # group as ``draft`` or retired. Do not copy ``sunset_at`` or
            # ``superseded_by_event_id``.
            status=_MINTED_GROUP_STATUS.value,
            last_seen_at=source.last_seen_at,
            metric_breakdown_columns=list(source.metric_breakdown_columns or []),
        ),
    )
    if not created:
        return target, False
    for fv in source.field_values:
        field_name = field_name_by_id.get(fv.field_definition_id)
        value = field_value_overrides.get(field_name or "", fv.value)
        session.add(
            EventFieldValue(
                id=uuid.uuid4(),
                event_id=target.id,
                field_definition_id=fv.field_definition_id,
                value=value,
                # A rule override replaces the hand-written value, so authored
                # provenance only survives when the value came through as-is.
                is_authored=fv.is_authored and value == fv.value,
            )
        )
    session.flush()
    return target, True


def _merge_event_into_group(
    session: Session,
    *,
    source: Event,
    target: Event,
    cardinality_threshold: int,
) -> None:
    if source.last_seen_at is not None and (
        target.last_seen_at is None or source.last_seen_at > target.last_seen_at
    ):
        target.last_seen_at = source.last_seen_at
    s_status = _ES(source.status) if source.status in _ES._value2member_map_ else _ES.draft
    t_status = _ES(target.status) if target.status in _ES._value2member_map_ else _ES.draft
    if s_status.value in _PROGRESSION_STATUSES and t_status.value in _PROGRESSION_STATUSES:
        # Both sides on the progression axis: the survivor takes the furthest
        # along, by ``event_status_rank`` over the band the two sets partition.
        # Either side retired: the target's status is left exactly as it is —
        # see ``_RETIRED_STATUSES`` for why the rank table cannot decide it. That
        # "leave it" is also what keeps the fold order-independent, because a
        # retired member then contributes nothing from any position in the walk.
        target.status = s_status if _rank(s_status) > _rank(t_status) else t_status
    target.metric_breakdown_columns = sorted(
        set(target.metric_breakdown_columns or []) | set(source.metric_breakdown_columns or [])
    )

    _move_event_tags(session, source=source, target=target)
    _move_event_meta_values(session, source=source, target=target)
    session.execute(
        update(EventPhoto).where(EventPhoto.event_id == source.id).values(event_id=target.id)
    )
    # Event-anchored discussion follows the event, because a comment is human
    # input no later pipeline step can rebuild. Only the event-anchored rows:
    # a photo-anchored comment hangs off ``photo_id`` and rides along with the
    # photo the line above just re-pointed.
    session.execute(
        update(EventPhotoComment)
        .where(EventPhotoComment.event_id == source.id)
        .values(event_id=target.id)
    )
    _merge_event_metric_rows(session, source_ids=[source.id], target_id=target.id)
    _merge_event_metric_breakdown_rows(session, source_ids=[source.id], target_id=target.id)
    _delete_event_anomalies(session, event_ids=[source.id, target.id])
    _move_variable_contexts(
        session, source=source, target=target, cardinality_threshold=cardinality_threshold
    )
    _move_variable_event_overrides(session, source=source, target=target)
    _move_variable_value_drifts(session, source=source, target=target)
    _move_property_drifts(session, source=source, target=target)
    # Re-point non-FK event references stored as strings or inside JSON lists.
    move_dangling_event_references(session, source=source, target=target)
    # Only event-scoped items name the event in ``scope_ref``/``scope_name``;
    # other scopes (such as value drift) keep their own ``scope_ref`` and update
    # ``event_id`` alone.
    session.execute(
        update(AlertDeliveryItem)
        .where(
            AlertDeliveryItem.event_id == source.id,
            AlertDeliveryItem.scope_ref == str(source.id),
        )
        # ``scope_name`` is String(255) while ``Event.name`` is String(500).
        .values(
            event_id=target.id,
            scope_ref=str(target.id),
            scope_name=trim_scope_name(target.name),
        )
    )
    session.execute(
        update(AlertDeliveryItem)
        .where(AlertDeliveryItem.event_id == source.id)
        .values(event_id=target.id)
    )
    session.delete(source)
    session.flush()


def _move_event_tags(session: Session, *, source: Event, target: Event) -> None:
    target_names = {tag.name for tag in target.tags}
    for tag in list(source.tags):
        if tag.name in target_names:
            session.delete(tag)
            continue
        source.tags.remove(tag)
        target.tags.append(tag)
        tag.event_id = target.id
        target_names.add(tag.name)


def _move_event_meta_values(session: Session, *, source: Event, target: Event) -> None:
    target_meta_ids = {value.meta_field_definition_id for value in target.meta_values}
    for meta_value in list(source.meta_values):
        if meta_value.meta_field_definition_id in target_meta_ids:
            session.delete(meta_value)
            continue
        source.meta_values.remove(meta_value)
        target.meta_values.append(meta_value)
        meta_value.event_id = target.id
        target_meta_ids.add(meta_value.meta_field_definition_id)


def _target_value_names_variable(variable: Variable | None, target_value: str | None) -> bool:
    """Return whether ``target_value`` still references ``variable`` via any token.

    Uses ``VariableIndex.tokens_of`` (matching ``record_variable_contexts``) so
    contexts are dropped when group-rule overrides replace a token with a literal.
    """
    if variable is None or target_value is None:
        return False
    return any(f"${{{token}}}" in target_value for token in VariableIndex.tokens_of(variable))


def _move_variable_contexts(
    session: Session,
    *,
    source: Event,
    target: Event,
    cardinality_threshold: int,
) -> None:
    """Migrate ``source``'s ``VariableValue`` contexts onto ``target`` before delete.

    Drops contexts whose variable is no longer referenced in ``target``'s field
    value. Folds collisions on ``uq_variable_value_context`` via
    ``ContextFacts.fold`` and re-points non-colliding rows.
    """
    contexts = list(
        session.execute(select(VariableValue).where(VariableValue.event_id == source.id)).scalars()
    )
    if not contexts:
        return

    target_values = {fv.field_definition_id: fv.value for fv in target.field_values}
    existing = {
        (row.variable_id, row.field_definition_id): row
        for row in session.execute(
            select(VariableValue).where(VariableValue.event_id == target.id)
        ).scalars()
    }
    variables = {
        variable.id: variable
        for variable in session.execute(
            select(Variable).where(Variable.id.in_({row.variable_id for row in contexts}))
        ).scalars()
    }

    for context in contexts:
        if not _target_value_names_variable(
            variables.get(context.variable_id), target_values.get(context.field_definition_id)
        ):
            session.delete(context)
            continue

        prior = existing.get((context.variable_id, context.field_definition_id))
        if prior is None:
            context.event_id = target.id
            existing[(context.variable_id, context.field_definition_id)] = context
            continue

        ContextFacts.of_row(prior).fold(
            ContextFacts.of_row(context), cardinality_threshold=cardinality_threshold
        ).write_to(prior)
        session.delete(context)


def _move_variable_event_overrides(session: Session, *, source: Event, target: Event) -> None:
    """Carry hand-authored per-event overrides onto ``target`` before delete.

    Target wins on ``uq_variable_event_value_override`` ``(variable_id, event_id)``;
    two authored value lists are never merged.
    """
    claimed = {
        row.variable_id
        for row in session.execute(
            select(VariableEventValueOverride).where(
                VariableEventValueOverride.event_id == target.id
            )
        ).scalars()
    }
    for override in session.execute(
        select(VariableEventValueOverride).where(VariableEventValueOverride.event_id == source.id)
    ).scalars():
        if override.variable_id in claimed:
            session.delete(override)
            continue
        override.event_id = target.id
        claimed.add(override.variable_id)


def _move_variable_value_drifts(session: Session, *, source: Event, target: Event) -> None:
    """Carry variable value-drift triage and scan ownership onto ``target`` before delete.

    Preserves ``accepted``/``snoozed``/``false_positive`` decisions; target wins
    on ``uq_variable_value_drift_context`` ``(variable_id, event_id)`` while
    absorbing ``source``'s owning scan rows and values so neither scan loses ownership.
    """
    target_by_var = {
        row.variable_id: row
        for row in session.execute(
            select(VariableValueDrift).where(VariableValueDrift.event_id == target.id)
        ).scalars()
    }
    for drift in session.execute(
        select(VariableValueDrift).where(VariableValueDrift.event_id == source.id)
    ).scalars():
        winner = target_by_var.get(drift.variable_id)
        if winner is not None:
            absorb_drift_scans(winner, drift, VALUE_DRIFT_SCANS)
            # An accepted row's values are what was accepted, not evidence.
            if winner.status != SCHEMA_DRIFT_STATUS_ACCEPTED:
                winner.observed_values = merge_observed_values(
                    winner.observed_values, drift.observed_values
                )
                winner.detected_at = max(winner.detected_at, drift.detected_at)
            session.delete(drift)
            continue
        drift.event_id = target.id
        target_by_var[drift.variable_id] = drift


def _move_property_drifts(session: Session, *, source: Event, target: Event) -> None:
    """Carry property-drift triage and scan ownership onto ``target`` before delete.

    Target wins on ``uq_property_drift`` ``(variable_id, event_id, kind)`` while
    absorbing ``source``'s owning scan rows so neither scan loses ownership.
    """
    target_by_key = {
        (row.variable_id, row.kind): row
        for row in session.execute(
            select(PropertyDrift).where(PropertyDrift.event_id == target.id)
        ).scalars()
    }
    for drift in session.execute(
        select(PropertyDrift).where(PropertyDrift.event_id == source.id)
    ).scalars():
        key = (drift.variable_id, drift.kind)
        winner = target_by_key.get(key)
        if winner is not None:
            absorb_drift_scans(winner, drift, PROPERTY_DRIFT_SCANS)
            session.delete(drift)
            continue
        drift.event_id = target.id
        target_by_key[key] = drift


def _merge_event_metric_rows(
    session: Session,
    *,
    source_ids: list[uuid.UUID],
    target_id: uuid.UUID,
) -> None:
    event_ids = [target_id, *source_ids]
    rows = session.execute(
        select(
            EventMetric.scan_config_id,
            EventMetric.bucket,
            func.sum(EventMetric.count),
        )
        .where(EventMetric.event_id.in_(event_ids))
        .group_by(EventMetric.scan_config_id, EventMetric.bucket)
    ).all()
    if not rows:
        return

    session.execute(delete(EventMetric).where(EventMetric.event_id.in_(event_ids)))
    for scan_config_id, bucket, count in rows:
        session.add(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=scan_config_id,
                event_id=target_id,
                event_type_id=None,
                bucket=bucket,
                count=int(count or 0),
            )
        )


def _merge_event_metric_breakdown_rows(
    session: Session,
    *,
    source_ids: list[uuid.UUID],
    target_id: uuid.UUID,
) -> None:
    event_ids = [target_id, *source_ids]
    rows = session.execute(
        select(
            EventMetricBreakdown.scan_config_id,
            EventMetricBreakdown.bucket,
            EventMetricBreakdown.breakdown_column,
            EventMetricBreakdown.breakdown_value,
            EventMetricBreakdown.is_other,
            func.sum(EventMetricBreakdown.count),
        )
        .where(EventMetricBreakdown.event_id.in_(event_ids))
        .group_by(
            EventMetricBreakdown.scan_config_id,
            EventMetricBreakdown.bucket,
            EventMetricBreakdown.breakdown_column,
            EventMetricBreakdown.breakdown_value,
            EventMetricBreakdown.is_other,
        )
    ).all()
    if not rows:
        return

    session.execute(
        delete(EventMetricBreakdown).where(EventMetricBreakdown.event_id.in_(event_ids))
    )
    for scan_config_id, bucket, breakdown_column, breakdown_value, is_other, count in rows:
        session.add(
            EventMetricBreakdown(
                id=uuid.uuid4(),
                scan_config_id=scan_config_id,
                event_id=target_id,
                event_type_id=None,
                bucket=bucket,
                breakdown_column=breakdown_column,
                breakdown_value=breakdown_value,
                is_other=bool(is_other),
                count=int(count or 0),
            )
        )


def _delete_event_anomalies(session: Session, *, event_ids: list[uuid.UUID]) -> None:
    scope_refs = [str(event_id) for event_id in event_ids]
    session.execute(
        delete(MetricAnomaly).where(
            MetricAnomaly.scope_type == "event",
            MetricAnomaly.scope_ref.in_(scope_refs),
        )
    )
    session.execute(
        delete(MetricAnomaly).where(
            MetricAnomaly.scope_type == "event",
            MetricAnomaly.event_id.in_(event_ids),
        )
    )
    session.execute(
        delete(MetricBreakdownAnomaly).where(
            MetricBreakdownAnomaly.scope_type == "event",
            MetricBreakdownAnomaly.scope_ref.in_(scope_refs),
        )
    )
    session.execute(
        delete(MetricBreakdownAnomaly).where(
            MetricBreakdownAnomaly.scope_type == "event",
            MetricBreakdownAnomaly.event_id.in_(event_ids),
        )
    )
    # The bands were scored against the pre-merge series of each event, and the
    # table has no ``event_id`` — ``scope_ref`` is the only key. The next metrics
    # run rescores the merged series and writes fresh ones.
    session.execute(
        delete(MetricBaseline).where(
            MetricBaseline.scope_type == "event",
            MetricBaseline.scope_ref.in_(scope_refs),
        )
    )
