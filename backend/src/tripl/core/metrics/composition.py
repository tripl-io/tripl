"""Pure bucket-alignment and ratio evaluator for composed metric series.

Takes already-loaded per-bucket series and returns new dictionaries. ``ratio``
and ``per_distinct_user`` densify onto the union of both series' buckets and map
a zero or absent denominator to ``None`` (never ``0``).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from tripl.core.bucketing import to_utc
from tripl.models.domain_enums import MetricComposition


def normalize_series(series: Mapping[datetime, float]) -> dict[datetime, float]:
    """Stamp every bucket key as aware UTC so independently sourced series align.

    Both sides must be normalized here, even if a caller already did it: warehouses
    and the app DB disagree on tz-awareness (ClickHouse and SQLite naive, PostgreSQL
    aware), and fixing one side only moves the crash.
    """
    return {to_utc(bucket): value for bucket, value in series.items()}


def union_buckets(*series: Mapping[datetime, float]) -> list[datetime]:
    """Return the sorted union of every bucket appearing in any given series."""
    buckets: set[datetime] = set()
    for one in series:
        buckets.update(to_utc(bucket) for bucket in one)
    return sorted(buckets)


def _divide_over_buckets(
    numerator: Mapping[datetime, float],
    denominator: Mapping[datetime, float],
) -> dict[datetime, float | None]:
    """Densify onto the union of buckets, then divide with zero-safe semantics."""
    result: dict[datetime, float | None] = {}
    for bucket in union_buckets(numerator, denominator):
        den = float(denominator.get(bucket, 0.0))
        num = float(numerator.get(bucket, 0.0))
        result[bucket] = None if den == 0 else num / den
    return result


def evaluate_composition(
    composition: MetricComposition | str,
    *,
    numerator: Mapping[datetime, float],
    denominator: Mapping[datetime, float] | None = None,
) -> dict[datetime, float | None]:
    """Combine numerator/denominator bucket series per the composition operator."""
    operator = (
        composition
        if isinstance(composition, MetricComposition)
        else MetricComposition(composition)
    )
    numerator = normalize_series(numerator)
    if operator is MetricComposition.single:
        return {bucket: float(value) for bucket, value in numerator.items()}
    if denominator is None:
        msg = f"composition {operator.value!r} requires a denominator series"
        raise ValueError(msg)
    return _divide_over_buckets(numerator, normalize_series(denominator))
