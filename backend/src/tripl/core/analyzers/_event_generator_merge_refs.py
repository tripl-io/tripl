"""Re-point non-FK and SET NULL event references during a group merge.

Handles forward-looking references stored as strings, JSON lists, or SET NULL
FKs: metric composition operands, anomaly scope overrides, alert rule filters,
chart annotations, open implementation tickets, and ``superseded_by_event_id``.
Historical records (revisions, delivery snapshots, audit logs, scan job
summaries, closed tickets) stay untouched.

Must not raise: this runs inside the ``apply_event_groups`` job, and an
exception here fails the whole job over one reference. Must not import
``tripl.worker``: ``core`` never does.
"""

from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from tripl.core.event_references import replace_preserving_order
from tripl.models.alert_delivery_item import trim_scope_name
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_filter import AlertRuleFilter
from tripl.models.anomaly_scope_override import AnomalyScopeOverride
from tripl.models.chart_annotation import ChartAnnotation
from tripl.models.domain_enums import (
    AlertRuleFilterField,
    ChartAnnotationScopeType,
    MetricComposition,
    MetricScopeType,
)
from tripl.models.event import Event
from tripl.models.implementation_ticket import ImplementationTicket
from tripl.models.metric_definition import MetricDefinition

__all__ = ["move_dangling_event_references"]

# An implementation ticket only speaks about unbuilt work while it is open.
_TICKET_STATUS_OPEN = "open"


def move_dangling_event_references(session: Session, *, source: Event, target: Event) -> None:
    """Re-point every non-FK (and SET NULL) reference from *source* to *target*.

    Called from ``_merge_event_into_group`` before ``session.delete(source)``.
    """
    _move_metric_composition_operands(session, source=source, target=target)
    _move_anomaly_scope_overrides(session, source=source, target=target)
    _move_alert_rule_filter_values(session, source=source, target=target)
    _move_chart_annotations(session, source=source, target=target)
    _move_implementation_ticket_event_ids(session, source=source, target=target)
    _move_superseded_pointers(session, source=source, target=target)


def _move_metric_composition_operands(session: Session, *, source: Event, target: Event) -> None:
    """Re-point ``event_composition`` metric event operands onto ``target``.

    If re-pointing makes both operands of a ``ratio`` metric equal, marks the
    metric with a collection error rather than silently computing a constant 1.0.
    Only ``composition == ratio`` is flagged; ``event_type_id`` columns are untouched.
    """
    definitions = session.execute(
        select(MetricDefinition).where(
            MetricDefinition.project_id == target.project_id,
            or_(
                MetricDefinition.numerator_event_id == source.id,
                MetricDefinition.denominator_event_id == source.id,
            ),
        )
    ).scalars()

    for definition in definitions:
        if definition.numerator_event_id == source.id:
            definition.numerator_event_id = target.id
        if definition.denominator_event_id == source.id:
            definition.denominator_event_id = target.id

        if (
            definition.composition == MetricComposition.ratio
            and definition.numerator_event_id is not None
            and definition.numerator_event_id == definition.denominator_event_id
        ):
            # Names THIS merge's source and target rather than the operands as
            # they were originally authored: when several events collapse into
            # one group they merge one at a time, so by the time the collision
            # appears the other operand has already become the target and
            # reporting it would just print the survivor's id twice.
            definition.mark_collection_error(
                "Both operands of this ratio now point at the same event: "
                f"{target.name!r} ({target.id}), after event {source.id} was merged "
                "into it by a scan group rule. The ratio would compute a constant "
                "1.0 — redefine the metric against two distinct events."
            )


def _move_anomaly_scope_overrides(session: Session, *, source: Event, target: Event) -> None:
    """Fold event-scoped ``AnomalyScopeOverride`` rows onto ``target`` per ``scan_config_id``.

    Folds per ``scan_config_id`` (matching ``None`` to ``None``) to satisfy the
    scope unique indexes, taking the stricter maximum of both thresholds and
    summing ``false_positive_count``. Touches only ``event``-scope rows.
    """
    source_ref = str(source.id)
    target_ref = str(target.id)
    rows = list(
        session.execute(
            select(AnomalyScopeOverride).where(
                AnomalyScopeOverride.project_id == target.project_id,
                AnomalyScopeOverride.scope_type == MetricScopeType.event.value,
                AnomalyScopeOverride.scope_ref.in_([source_ref, target_ref]),
            )
        ).scalars()
    )
    existing = {row.scan_config_id: row for row in rows if row.scope_ref == target_ref}

    for row in rows:
        if row.scope_ref != source_ref:
            continue
        prior = existing.get(row.scan_config_id)
        if prior is None:
            row.scope_ref = target_ref
            # Both arms relabel from ``Event.name`` (String(500)) into a
            # String(255) column. An untrimmed name would raise and fail the
            # whole ``apply_event_groups`` job.
            row.scope_name = trim_scope_name(target.name)
            existing[row.scan_config_id] = row
            continue
        prior.sigma_threshold = max(prior.sigma_threshold, row.sigma_threshold)
        prior.min_expected_count = max(prior.min_expected_count, row.min_expected_count)
        prior.false_positive_count += row.false_positive_count
        prior.scope_name = trim_scope_name(target.name)
        session.delete(row)


def _move_alert_rule_filter_values(session: Session, *, source: Event, target: Event) -> None:
    """Replace ``source.id`` with ``target.id`` in ``event``-field alert rule filters.

    Filters in Python rather than SQL JSON containment so tests run identically
    on SQLite and PostgreSQL. Keeps the rule enabled because the stream survives.
    """
    source_ref = str(source.id)
    target_ref = str(target.id)
    for row in session.execute(
        select(AlertRuleFilter)
        .join(AlertRule, AlertRuleFilter.rule_id == AlertRule.id)
        .where(AlertRuleFilter.field == AlertRuleFilterField.event.value)
    ).scalars():
        values = [str(value) for value in (row.values or [])]
        if source_ref not in values:
            continue
        row.values = replace_preserving_order(values, source_ref, target_ref)


def _move_superseded_pointers(session: Session, *, source: Event, target: Event) -> None:
    """Re-point ``superseded_by_event_id`` from ``source`` to ``target``.

    If ``target`` itself pointed at ``source``, clears ``target.superseded_by_event_id``
    instead of creating a self-reference (which ``_resolve_successor`` rejects with 400).
    """
    for row in session.execute(
        select(Event).where(
            Event.superseded_by_event_id == source.id,
            Event.id != target.id,
        )
    ).scalars():
        row.superseded_by_event_id = target.id
    if target.superseded_by_event_id == source.id:
        target.superseded_by_event_id = None


def _move_chart_annotations(session: Session, *, source: Event, target: Event) -> None:
    """Re-point event-scoped ``ChartAnnotation`` markers onto ``target``.

    Leaves ``label``, ``description``, and non-event annotations untouched.
    """
    for row in session.execute(
        select(ChartAnnotation).where(
            ChartAnnotation.project_id == target.project_id,
            ChartAnnotation.scope_type == ChartAnnotationScopeType.event.value,
            ChartAnnotation.scope_ref == str(source.id),
        )
    ).scalars():
        row.scope_ref = str(target.id)


def _move_implementation_ticket_event_ids(
    session: Session, *, source: Event, target: Event
) -> None:
    """Replace ``source.id`` with ``target.id`` in open ``ImplementationTicket.event_ids``.

    Leaves closed tickets untouched because they record delivered history.
    """
    source_ref = str(source.id)
    target_ref = str(target.id)
    for ticket in session.execute(
        select(ImplementationTicket).where(
            ImplementationTicket.project_id == target.project_id,
            ImplementationTicket.status == _TICKET_STATUS_OPEN,
        )
    ).scalars():
        event_ids = [str(value) for value in (ticket.event_ids or [])]
        if source_ref not in event_ids:
            continue
        ticket.event_ids = replace_preserving_order(event_ids, source_ref, target_ref)
