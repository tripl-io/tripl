"""Clear references to events or event types being deleted.

Delete-path sibling of ``core.analyzers._event_generator_merge_refs``, sharing
list rules via ``core.event_references``. Emptied alert rules are disabled
(matching ``disable_rules_bound_to_scan``) rather than refusing deletes or
cascading away delivery history.

``metric_anomalies``, ``metric_breakdown_anomalies``, and ``release_regressions``
use ``ON DELETE SET NULL`` on ``event_id``. Because NULL ``event_id`` bypasses
archived-event suppression and matches every event filter in
``filter_matches_anomaly``, delete rows here that match by FK or by ``scope_ref``.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.event_references import drop_preserving_order, plan_alert_filter_change
from tripl.core.id_chunks import chunked
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_filter import AlertRuleFilter
from tripl.models.anomaly_scope_override import AnomalyScopeOverride
from tripl.models.chart_annotation import ChartAnnotation
from tripl.models.domain_enums import (
    AlertRuleFilterField,
    ChartAnnotationScopeType,
    MetricScopeType,
)
from tripl.models.implementation_ticket import ImplementationTicket
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_baseline import MetricBaseline
from tripl.models.metric_breakdown_anomaly import MetricBreakdownAnomaly
from tripl.models.release_regression import ReleaseRegression
from tripl.services.alerting.alerting_destinations import clear_rule_states

__all__ = [
    "DELETE_PATH_COLUMNS",
    "drop_dangling_event_references",
    "drop_dangling_event_type_references",
]

# Exactly the event-reference (table, column) pairs this module touches. The FK
# ledger asserts against it, so a reference that gains a delete-path policy here cannot keep a
# merge-only reason over there.
DELETE_PATH_COLUMNS: frozenset[tuple[str, str]] = frozenset(
    {
        ("metric_anomalies", "event_id"),
        ("metric_anomalies", "scope_ref"),
        ("metric_baselines", "scope_ref"),
        ("metric_breakdown_anomalies", "event_id"),
        ("metric_breakdown_anomalies", "scope_ref"),
        ("release_regressions", "event_id"),
        ("release_regressions", "scope_ref"),
        ("anomaly_scope_overrides", "scope_ref"),
        ("alert_rule_filters", "values"),
        ("chart_annotations", "scope_ref"),
        ("implementation_tickets", "event_ids"),
    }
)

_TICKET_STATUS_OPEN = "open"


async def drop_dangling_event_references(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    event_ids: Sequence[uuid.UUID],
) -> None:
    """Remove references to ``event_ids`` that would outlive the deleted rows.

    Call before deleting the events so cleanup stays in the caller's
    transaction before FK actions run. Does not commit; the caller commits.
    """
    if not event_ids:
        return
    await _drop_scoped_references(
        session, project_id=project_id, scope=MetricScopeType.event, dead_ids=list(event_ids)
    )
    await _drop_ticket_event_ids(
        session, project_id=project_id, dead_refs={str(event_id) for event_id in event_ids}
    )


async def drop_dangling_event_type_references(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    event_type_ids: Sequence[uuid.UUID],
) -> None:
    """Remove the references scoped to event types that are about to be deleted.

    Covers the types only, not their events: a caller whose delete takes events
    along also calls ``drop_dangling_event_references``. Call BEFORE the delete,
    or the anomaly rows have already lost their ``event_type_id``.
    """
    if not event_type_ids:
        return
    await _drop_scoped_references(
        session,
        project_id=project_id,
        scope=MetricScopeType.event_type,
        dead_ids=list(event_type_ids),
    )


async def _drop_scoped_references(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    scope: MetricScopeType,
    dead_ids: list[uuid.UUID],
) -> None:
    for chunk in chunked(dead_ids):
        refs = {str(dead_id) for dead_id in chunk}
        await _delete_orphan_detections(session, scope=scope, dead_ids=chunk, dead_refs=refs)
        await _delete_scope_overrides(session, project_id=project_id, scope=scope, dead_refs=refs)
        await _delete_chart_annotations(
            session,
            project_id=project_id,
            scope=ChartAnnotationScopeType(scope.value),
            dead_refs=refs,
        )
    await _apply_alert_filter_changes(
        session,
        project_id=project_id,
        field=AlertRuleFilterField(scope.value),
        dead_refs={str(dead_id) for dead_id in dead_ids},
    )


async def _delete_orphan_detections(
    session: AsyncSession,
    *,
    scope: MetricScopeType,
    dead_ids: list[uuid.UUID],
    dead_refs: set[str],
) -> None:
    """Delete detection rows matching a deleted entity by FK or by ``scope_ref``.

    Either key alone is enough, as in ``_delete_event_anomalies`` on merge.
    ``release_regressions`` are rebuilt per scan, but until then an orphan with a
    NULL ``event_id`` passes every event filter. ``metric_baselines`` have only
    ``scope_ref``, and their orphans would stay until they age out.
    """
    # The FK column is ``event_id`` or ``event_type_id``, matching the scope.
    fk = f"{scope.value}_id"
    await session.execute(
        delete(MetricAnomaly)
        .where(
            MetricAnomaly.scope_type == scope,
            or_(
                getattr(MetricAnomaly, fk).in_(dead_ids),
                MetricAnomaly.scope_ref.in_(dead_refs),
            ),
        )
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        delete(MetricBreakdownAnomaly)
        .where(
            MetricBreakdownAnomaly.scope_type == scope,
            or_(
                getattr(MetricBreakdownAnomaly, fk).in_(dead_ids),
                MetricBreakdownAnomaly.scope_ref.in_(dead_refs),
            ),
        )
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        delete(MetricBaseline)
        .where(
            MetricBaseline.scope_type == scope,
            MetricBaseline.scope_ref.in_(dead_refs),
        )
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        delete(ReleaseRegression)
        .where(
            ReleaseRegression.scope_type == scope,
            or_(
                getattr(ReleaseRegression, fk).in_(dead_ids),
                ReleaseRegression.scope_ref.in_(dead_refs),
            ),
        )
        .execution_options(synchronize_session=False)
    )


async def _delete_scope_overrides(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    scope: MetricScopeType,
    dead_refs: set[str],
) -> None:
    """Drop ``AnomalyScopeOverride`` rows for deleted entities.

    Filters by ``scope_type`` because ``scope_ref`` is polymorphic across
    multiple scope types and must not collide with another scope.
    """
    await session.execute(
        delete(AnomalyScopeOverride)
        .where(
            AnomalyScopeOverride.project_id == project_id,
            AnomalyScopeOverride.scope_type == scope,
            AnomalyScopeOverride.scope_ref.in_(dead_refs),
        )
        .execution_options(synchronize_session=False)
    )


async def _delete_chart_annotations(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    scope: ChartAnnotationScopeType,
    dead_refs: set[str],
) -> None:
    """Delete scoped markers whose chart is gone.

    Do not turn them into project-wide markers: a deleted event's annotation
    would then appear on every chart in the project.
    """
    await session.execute(
        delete(ChartAnnotation)
        .where(
            ChartAnnotation.project_id == project_id,
            ChartAnnotation.scope_type == scope,
            ChartAnnotation.scope_ref.in_(dead_refs),
        )
        .execution_options(synchronize_session=False)
    )


async def _apply_alert_filter_changes(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    field: AlertRuleFilterField,
    dead_refs: set[str],
) -> None:
    """Rewrite or delete alert filters naming deleted entities.

    Rules whose inclusive filter empties are disabled and their states cleared, as
    in ``disable_rules_bound_to_scan``. Filters are matched in Python because JSON
    containment is PostgreSQL-only and the tests run on SQLite. The read is limited
    to the project so one delete does not load every filter in the instance.
    """
    rows = (
        (
            await session.execute(
                select(AlertRuleFilter)
                .join(AlertRule, AlertRuleFilter.rule_id == AlertRule.id)
                .join(AlertDestination, AlertRule.destination_id == AlertDestination.id)
                .where(
                    AlertDestination.project_id == project_id,
                    AlertRuleFilter.field == field,
                )
            )
        )
        .scalars()
        .all()
    )

    disable_rule_ids: list[uuid.UUID] = []
    for row in rows:
        change = plan_alert_filter_change(
            operator=row.operator, values=row.values or [], removed=dead_refs
        )
        if change is None:
            continue
        if not change.delete_filter:
            row.values = change.remaining
            continue
        if change.disable_rule:
            disable_rule_ids.append(row.rule_id)
        await session.delete(row)

    if not disable_rule_ids:
        return
    for rule in (
        (await session.execute(select(AlertRule).where(AlertRule.id.in_(disable_rule_ids))))
        .scalars()
        .all()
    ):
        rule.enabled = False
    await session.flush()
    await clear_rule_states(session, disable_rule_ids)


async def _drop_ticket_event_ids(
    session: AsyncSession, *, project_id: uuid.UUID, dead_refs: set[str]
) -> None:
    """Drop deleted event ids from open ``ImplementationTicket`` rows.

    Closed tickets record what shipped and are never modified.
    """
    for ticket in (
        (
            await session.execute(
                select(ImplementationTicket).where(
                    ImplementationTicket.project_id == project_id,
                    ImplementationTicket.status == _TICKET_STATUS_OPEN,
                )
            )
        )
        .scalars()
        .all()
    ):
        event_ids = [str(value) for value in (ticket.event_ids or [])]
        if not dead_refs.intersection(event_ids):
            continue
        ticket.event_ids = drop_preserving_order(event_ids, dead_refs)
