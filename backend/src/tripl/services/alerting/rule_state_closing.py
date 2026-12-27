"""How an alert incident is named, locked and closed.

Shared by worker dispatch (``metrics/dispatch.py``) and the API services that stop a
metric or the last scheduled scan. The core is sync; the API runs it with ``run_sync``.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Sequence
from datetime import UTC, datetime

from sqlalchemy import ColumnExpressionArgument, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tripl.alerting_matching import (
    PROJECT_GLOBAL_SCOPE_TYPES,
    SCOPE_METRIC,
    is_project_global_scope,
)
from tripl.metric_monitoring import monitored_metric_criteria
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_state import AlertRuleState
from tripl.models.domain_enums import AnomalyDirection, MetricKind
from tripl.models.metric_definition import MetricDefinition
from tripl.models.scan_config import ScanConfig
from tripl.services.alerting.send_queue import queue_pagerduty_resolves

_CORRELATION_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "tripl-alert-correlation")

# Non-UUID partition literal for project-global scopes in
# ``correlation_group_id``, guaranteed disjoint from any ``scan_config_id``
# UUID and independent of config lifecycle. Do not hash ``project_id`` here:
# ``rule_id`` already implies the project and a UUID would overlap config IDs.
_PROJECT_GLOBAL_PARTITION = "project-global"


def scope_partition_id(scope_type: str, *, config_id: uuid.UUID | None) -> uuid.UUID | None:
    """Return ``None`` for ``PROJECT_GLOBAL_SCOPE_TYPES``, else ``config_id``.

    ``AlertRuleState``, ``AlertPendingItem`` and ``correlation_group_id`` must all use
    this value, so every pass in a project shares one state row, one cooldown and one
    inbox handle. ``alerting_deliveries`` repeats the rule in its own code, for ``metric`` only.
    """
    return None if is_project_global_scope(scope_type) else config_id


def correlation_group_id(
    *,
    scan_config_id: uuid.UUID | None,
    rule_id: uuid.UUID,
    scope_type: str,
    scope_ref: str,
    direction: str,
) -> uuid.UUID:
    """Return a stable UUIDv5 handle for one incident: ``(partition, rule, scope, direction)``.

    Omits ``bucket`` so inbox decisions survive until ``_release_incident_decisions``;
    includes scope so suppression stays per-scope. Callers pass
    ``scope_partition_id`` (``None`` hashes as ``_PROJECT_GLOBAL_PARTITION``).
    """
    partition = _PROJECT_GLOBAL_PARTITION if scan_config_id is None else str(scan_config_id)
    return uuid.uuid5(
        _CORRELATION_NAMESPACE,
        f"{partition}:{rule_id}:{scope_type}:{scope_ref}:{direction}",
    )


def lock_project_global_states(
    session: Session, *criteria: ColumnExpressionArgument[bool]
) -> Sequence[AlertRuleState]:
    """Lock and return the matching project-global states until transaction end.

    One statement in one order for every caller, so two of them cannot deadlock.
    """
    return session.scalars(
        select(AlertRuleState)
        .where(AlertRuleState.scan_config_id.is_(None), *criteria)
        .order_by(AlertRuleState.rule_id, AlertRuleState.scope_type, AlertRuleState.scope_ref)
        .with_for_update()
    ).all()


def close_rule_states(
    session: Session,
    *,
    project_id: uuid.UUID,
    states: Iterable[AlertRuleState],
    config_id: uuid.UUID | None,
    now: datetime,
) -> None:
    """Close the active ``states`` and queue their PagerDuty resolves in this transaction.

    Resolves both directions of a closed state because ``AlertRuleState`` carries none.
    A closed state is skipped, so a later pass cannot resolve it again.
    """
    group_ids: list[uuid.UUID] = []
    for state in states:
        if not state.is_active:
            continue
        state.is_active = False
        state.closed_at = now
        group_ids.extend(
            correlation_group_id(
                scan_config_id=scope_partition_id(state.scope_type, config_id=config_id),
                rule_id=state.rule_id,
                scope_type=state.scope_type,
                scope_ref=state.scope_ref,
                direction=direction.value,
            )
            for direction in AnomalyDirection
        )
    if group_ids:
        queue_pagerduty_resolves(session, project_id, group_ids)


def scan_dispatched_state_criteria(
    session: Session, project_id: uuid.UUID
) -> list[ColumnExpressionArgument[bool]]:
    """Criteria for the project-global states that only a scan run dispatches and closes.

    Leaves out monitored fact and SQL metrics, whose own collection does both. An archived
    or unmonitored one is included, so a scan run still closes its open state.
    """
    self_dispatched_refs = [
        str(metric_id)
        for metric_id in session.scalars(
            select(MetricDefinition.id).where(
                MetricDefinition.project_id == project_id,
                *monitored_metric_criteria(),
                MetricDefinition.kind != MetricKind.event_composition,
            )
        )
    ]
    criteria: list[ColumnExpressionArgument[bool]] = [
        AlertRuleState.scope_type.in_(PROJECT_GLOBAL_SCOPE_TYPES),
    ]
    if self_dispatched_refs:
        criteria.append(
            or_(
                AlertRuleState.scope_type != SCOPE_METRIC,
                AlertRuleState.scope_ref.not_in(self_dispatched_refs),
            )
        )
    return criteria


def _close_after_config_change(
    session: Session, project_id: uuid.UUID, criteria: Sequence[ColumnExpressionArgument[bool]]
) -> None:
    """Close the project's matching open states because a user changed what is monitored.

    Clears ``last_notified_at``: this is not a recovery, and a cooldown left running would
    silence the next firing after PagerDuty has already been told to resolve.
    """
    project_rule_ids = (
        select(AlertRule.id)
        .join(AlertDestination, AlertRule.destination_id == AlertDestination.id)
        .where(AlertDestination.project_id == project_id)
    )
    states = lock_project_global_states(
        session,
        AlertRuleState.rule_id.in_(project_rule_ids),
        AlertRuleState.is_active.is_(True),
        *criteria,
    )
    for state in states:
        state.last_notified_at = None
    close_rule_states(
        session, project_id=project_id, states=states, config_id=None, now=datetime.now(UTC)
    )


async def close_metric_rule_states(
    session: AsyncSession, *, project_id: uuid.UUID, metric_ids: Collection[uuid.UUID]
) -> None:
    """Close the open states of ``metric_ids`` in the caller's transaction."""
    await session.run_sync(
        _close_after_config_change,
        project_id,
        [
            AlertRuleState.scope_type == SCOPE_METRIC,
            AlertRuleState.scope_ref.in_([str(metric_id) for metric_id in metric_ids]),
        ],
    )


async def project_has_scheduled_scan(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    exclude_scan_ids: Collection[uuid.UUID] = (),
) -> bool:
    """Return whether ``project_id`` still has a scheduled scan outside ``exclude_scan_ids``."""
    stmt = select(ScanConfig.id).where(
        ScanConfig.project_id == project_id,
        ScanConfig.interval.is_not(None),
        ScanConfig.time_column.is_not(None),
    )
    if exclude_scan_ids:
        stmt = stmt.where(ScanConfig.id.not_in(exclude_scan_ids))
    return await session.scalar(stmt.limit(1)) is not None


async def close_scan_dependent_rule_states(session: AsyncSession, *, project_id: uuid.UUID) -> None:
    """Close the open states only a scan run closes, once no scheduled scan is left to do it."""
    criteria = await session.run_sync(scan_dispatched_state_criteria, project_id)
    await session.run_sync(_close_after_config_change, project_id, criteria)
