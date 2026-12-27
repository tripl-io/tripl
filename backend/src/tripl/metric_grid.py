"""Bucket grid resolution for catalog metrics.

``sql`` and ``fact`` metrics use ``MetricDefinition.interval``.
``event_composition`` metrics leave ``interval`` NULL and inherit the
``ScanConfig.interval`` from their most recent ``MetricValue.scan_config_id``.
Freshness uses ``max(recent_window, 3 * interval)`` so daily/weekly metrics do
not expire prematurely.

Pure leaf (models and SQLAlchemy only) returning a statement so async routes
and sync worker tasks share one rule without drifting.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import ColumnExpressionArgument, Row, Select, and_, func, select
from sqlalchemy.orm import InstrumentedAttribute

from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.scan_config import ScanConfig


@dataclass(frozen=True)
class MetricGrid:
    """The resolved grid of one catalog metric."""

    metric_definition_id: uuid.UUID
    project_id: uuid.UUID
    # Own interval, else the inherited source-scan interval, else None. A metric
    # with neither has no grid to be scored on; callers fall back to the bare
    # recent window (classification) or skip the metric entirely (detection).
    interval: str | None
    # The source scan its newest stored value was collected under, or None. Kept
    # alongside the interval because the series read path reports it to the UI.
    scan_config_id: uuid.UUID | None


MetricGridRow = Row[uuid.UUID, uuid.UUID, str | None, uuid.UUID | None]


def metric_grid_stmt(
    *criteria: ColumnExpressionArgument[bool],
) -> Select[uuid.UUID, uuid.UUID, str | None, uuid.UUID | None]:
    """Select ``(metric_id, project_id, effective_interval, scan_config_id)``.

    Yields one row per matching ``MetricDefinition`` even with no stored values.
    Uses a ``ROW_NUMBER()`` window bounded to matching metrics with non-null
    ``scan_config_id`` so it never scans all of ``metric_values``.
    """
    matching_metric_ids = select(MetricDefinition.id).where(*criteria).scalar_subquery()
    source_scans = (
        select(
            MetricValue.metric_definition_id.label("metric_definition_id"),
            MetricValue.scan_config_id.label("scan_config_id"),
            func.row_number()
            .over(
                partition_by=MetricValue.metric_definition_id,
                order_by=MetricValue.bucket.desc(),
            )
            .label("row_num"),
        )
        .where(
            MetricValue.metric_definition_id.in_(matching_metric_ids),
            MetricValue.scan_config_id.is_not(None),
        )
        .subquery()
    )
    return (
        select(
            MetricDefinition.id,
            MetricDefinition.project_id,
            # The rule itself: own grid first, inherited source-scan grid second.
            func.coalesce(MetricDefinition.interval, ScanConfig.interval),
            source_scans.c.scan_config_id,
        )
        .select_from(MetricDefinition)
        .outerjoin(
            source_scans,
            and_(
                source_scans.c.metric_definition_id == MetricDefinition.id,
                source_scans.c.row_num == 1,
            ),
        )
        .outerjoin(ScanConfig, ScanConfig.id == source_scans.c.scan_config_id)
        .where(*criteria)
    )


def metric_grids(rows: Iterable[MetricGridRow]) -> dict[uuid.UUID, MetricGrid]:
    """Fold :func:`metric_grid_stmt` rows into a lookup keyed by metric id."""
    return {
        metric_definition_id: MetricGrid(
            metric_definition_id=metric_definition_id,
            project_id=project_id,
            # A native enum column comes back as a StrEnum member; normalize to
            # the plain value so callers can compare and dict-key it freely.
            interval=None if interval is None else str(interval),
            scan_config_id=scan_config_id,
        )
        for metric_definition_id, project_id, interval, scan_config_id in rows
    }


def grid_population_filter(
    scan_config_column: InstrumentedAttribute[uuid.UUID | None],
    *,
    interval: str | None,
    scan_config_id: uuid.UUID | None,
) -> ColumnExpressionArgument[bool]:
    """Limit one metric's ``MetricValue`` or ``MetricValueBreakdown`` rows to its series.

    The caller must also filter by metric and sum the rows per bucket.
    Do not filter to ``scan_config_id`` alone: each source config stores only its own
    part of an ``event_composition`` value.
    Do not drop ``interval``: hourly and daily values cannot be added.
    ``scan_config_id=None`` (``sql`` and ``fact``) matches only NULL rows.
    Known gap: two configs that scan the same rows on one interval are counted twice.
    """
    if scan_config_id is None:
        return scan_config_column.is_(None)
    on_grid = ScanConfig.interval.is_(None) if interval is None else ScanConfig.interval == interval
    return scan_config_column.in_(select(ScanConfig.id).where(on_grid).scalar_subquery())
