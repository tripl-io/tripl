"""Project-wide owner-only reset of stored anomalies, baselines, and drifts.

Clears anomalies (``metric_anomalies``, ``metric_breakdown_anomalies``, and
``metric_baselines``) and drifts (``schema_drifts``, ``distribution_drifts``)
independently. Both support ``dry_run=True`` using the same SQL filter, delete
with ``synchronize_session=False``, commit, and are idempotent.

Anomaly scoping is dual to match ``worker/tasks/metrics/signals.py``: scan
anomalies match the project's ``ScanConfig`` ids, while project-global
``metric`` anomalies have NULL ``scan_config_id`` and match ``scope_ref``
against the project's ``MetricDefinition`` ids.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement

from tripl.core.analyzers.anomaly_detector import SCOPE_METRIC
from tripl.models.distribution_drift import DistributionDrift
from tripl.models.event_type import EventType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_baseline import MetricBaseline
from tripl.models.metric_breakdown_anomaly import MetricBreakdownAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.scan_config import ScanConfig
from tripl.models.schema_drift import SchemaDrift
from tripl.services.signals.anomaly_lock import lock_project_anomalies_for_request


async def _count_or_delete(
    session: AsyncSession,
    model: type[object],
    conditions: list[ColumnElement[bool]],
    *,
    dry_run: bool,
) -> int:
    """Delete the rows matching *conditions*, or only count them on a dry run.

    One filter feeds both statements, so the preview can never describe a
    different set of rows than the delete would remove.
    """
    if dry_run:
        count = await session.execute(select(func.count()).select_from(model).where(*conditions))
        return int(count.scalar() or 0)
    result = await session.execute(
        delete(model).where(*conditions).execution_options(synchronize_session=False)
    )
    return int(getattr(result, "rowcount", 0) or 0)


def _period_conditions(
    column: InstrumentedAttribute[datetime],
    *,
    before: datetime | None,
    after: datetime | None,
) -> list[ColumnElement[bool]]:
    """Half-open period filter on *column*: ``after <= column < before``.

    Both bounds are optional; passing neither deletes across all time.
    """
    conditions: list[ColumnElement[bool]] = []
    if after is not None:
        conditions.append(column >= after)
    if before is not None:
        conditions.append(column < before)
    return conditions


async def reset_project_anomalies(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    before: datetime | None,
    after: datetime | None,
    dry_run: bool = False,
) -> dict[str, int]:
    """Delete every metric + breakdown anomaly and baseline in *project_id* within the period.

    Returns per-table deleted counts. Commits; idempotent.
    """
    if not dry_run:
        await lock_project_anomalies_for_request(session, project_id)
    project_scan_configs = select(ScanConfig.id).where(ScanConfig.project_id == project_id)
    # ``scope_ref`` stores ``str(metric_definition_id)`` (see signals.py); load the
    # ids and format them the same way so the comparison matches regardless of how
    # UUIDs are stored on the backing dialect.
    metric_scope_refs = [
        str(metric_id)
        for metric_id in (
            await session.execute(
                select(MetricDefinition.id).where(MetricDefinition.project_id == project_id)
            )
        )
        .scalars()
        .all()
    ]

    anomaly_scope = or_(
        MetricAnomaly.scan_config_id.in_(project_scan_configs),
        and_(
            MetricAnomaly.scan_config_id.is_(None),
            MetricAnomaly.scope_type == SCOPE_METRIC,
            MetricAnomaly.scope_ref.in_(metric_scope_refs),
        ),
    )
    anomaly_count = await _count_or_delete(
        session,
        MetricAnomaly,
        [anomaly_scope, *_period_conditions(MetricAnomaly.bucket, before=before, after=after)],
        dry_run=dry_run,
    )

    # Breakdown anomalies always carry a non-NULL ``scan_config_id`` (metric-scope
    # rows have no breakdowns), so scan-config scoping is complete on its own.
    breakdown_count = await _count_or_delete(
        session,
        MetricBreakdownAnomaly,
        [
            MetricBreakdownAnomaly.scan_config_id.in_(
                select(ScanConfig.id).where(ScanConfig.project_id == project_id)
            ),
            *_period_conditions(MetricBreakdownAnomaly.bucket, before=before, after=after),
        ],
        dry_run=dry_run,
    )

    # Baselines are written only for scan-scoped series (never ``metric``
    # scope), and ``scan_config_id`` is NOT NULL, so scan-config scoping is
    # complete here too.
    baseline_count = await _count_or_delete(
        session,
        MetricBaseline,
        [
            MetricBaseline.scan_config_id.in_(
                select(ScanConfig.id).where(ScanConfig.project_id == project_id)
            ),
            *_period_conditions(MetricBaseline.bucket, before=before, after=after),
        ],
        dry_run=dry_run,
    )

    if not dry_run:
        await session.commit()
    return {
        "metric_anomalies": anomaly_count,
        "metric_breakdown_anomalies": breakdown_count,
        "metric_baselines": baseline_count,
    }


async def reset_project_drifts(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    before: datetime | None,
    after: datetime | None,
    dry_run: bool = False,
) -> dict[str, int]:
    """Delete schema and distribution drifts in ``project_id`` within the period.

    Schema drifts filter ``detected_at`` and scope via ``EventType.project_id``
    (catching rows whose deleted scan left ``scan_config_id`` NULL). Distribution
    drifts filter ``bucket`` via project scan configs. Commits; idempotent.
    """
    schema_count = await _count_or_delete(
        session,
        SchemaDrift,
        [
            SchemaDrift.event_type_id.in_(
                select(EventType.id).where(EventType.project_id == project_id)
            ),
            *_period_conditions(SchemaDrift.detected_at, before=before, after=after),
        ],
        dry_run=dry_run,
    )
    distribution_count = await _count_or_delete(
        session,
        DistributionDrift,
        [
            DistributionDrift.scan_config_id.in_(
                select(ScanConfig.id).where(ScanConfig.project_id == project_id)
            ),
            *_period_conditions(DistributionDrift.bucket, before=before, after=after),
        ],
        dry_run=dry_run,
    )

    if not dry_run:
        await session.commit()
    return {
        "schema_drifts": schema_count,
        "distribution_drifts": distribution_count,
    }
