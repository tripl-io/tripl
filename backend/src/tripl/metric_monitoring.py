"""Authoritative monitoring predicate for catalog metrics.

A catalog metric is monitored only when ``status == "active"`` and
``anomaly_detection_enabled`` is true. Non-active metrics stop collecting and
keep historical ``MetricAnomaly`` rows on charts; requiring ``active`` prevents
frozen anomalies from alerting or showing as open signals, and avoids zero-fill
false outages on draft metrics.

Pure leaf (models only) shared by async request paths and sync worker tasks.
"""

from __future__ import annotations

from sqlalchemy import ColumnExpressionArgument

from tripl.models.domain_enums import MetricStatus
from tripl.models.metric_definition import MetricDefinition


def monitored_metric_criteria() -> tuple[ColumnExpressionArgument[bool], ...]:
    """SQLAlchemy predicates for monitored metrics, for ``.where(*...)``.

    Intentionally unscoped by project so callers add their own single-project
    or multi-project filter.
    """
    return (
        MetricDefinition.status == MetricStatus.active.value,
        MetricDefinition.anomaly_detection_enabled.is_(True),
    )


def is_metric_monitored(metric: MetricDefinition) -> bool:
    """Python counterpart to :func:`monitored_metric_criteria` for ORM rows.

    ``MetricStatus`` is a ``StrEnum``, so equality matches both the enum member
    and plain strings. Kept in sync with :func:`monitored_metric_criteria` by
    ``tests/test_metric_monitoring.py``.
    """
    return metric.status == MetricStatus.active and metric.anomaly_detection_enabled
