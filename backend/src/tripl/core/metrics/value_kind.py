"""Shared value-kind classifier for catalog metric series.

Count-shaped series (fact single count / count_distinct, event_composition single)
zero-fill missing buckets and apply min_expected_count gating. Fractional series
(ratios, averages, sums, min/max, raw SQL) keep gaps absent.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
)

if TYPE_CHECKING:
    from tripl.models.metric_definition import MetricDefinition

_COUNT_SHAPED_AGGREGATIONS = {
    MetricAggregation.count,
    MetricAggregation.count_distinct,
}


def _coerce(value: object, enum_cls: type) -> object:
    """Return ``value`` as ``enum_cls`` (StrEnum), accepting raw strings too."""
    if value is None or isinstance(value, enum_cls):
        return value
    try:
        return enum_cls(value)
    except ValueError:
        return None


def is_count_shaped(metric: MetricDefinition) -> bool:
    """Whether a metric's series is count-shaped (zero-fillable / gate-able).

    Defaults to ``True`` for anything not explicitly classified as fractional.
    """
    kind = _coerce(metric.kind, MetricKind)
    if kind is MetricKind.sql:
        return False
    if kind is MetricKind.event_composition:
        composition = _coerce(metric.composition, MetricComposition)
        return composition is MetricComposition.single
    if kind is MetricKind.fact:
        composition = _coerce(metric.composition, MetricComposition)
        if composition is MetricComposition.ratio:
            return False
        aggregation = _coerce(metric.aggregation, MetricAggregation)
        return aggregation in _COUNT_SHAPED_AGGREGATIONS
    return True
