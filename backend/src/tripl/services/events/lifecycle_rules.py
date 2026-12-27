"""Pure lifecycle watch arithmetic, with no database access.

Shared by ``worker.tasks.lifecycle``, ``lifecycle_service``, and
``duplicate_service``. A window counts every overlapping bucket because
``event_metrics.bucket`` stores bucket start times: filtering by start alone
misses daily buckets started before the window and causes findings to flap.
Bucket width comes from the scan interval, defaulting to one hour.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta

from tripl.core.bucketing import to_utc
from tripl.services.signals.monitoring_utils import scan_interval_to_timedelta

#: "Still receiving volume" for a deprecated event past its sunset.
SUNSET_VOLUME_WINDOW = timedelta(hours=24)
#: "Receiving no volume" for a successor.
SUCCESSOR_SILENCE_WINDOW = timedelta(days=7)
#: The window the migration progress averages over (``daily_avg_7d``).
ADOPTION_WINDOW = timedelta(days=7)
#: Width assumed for a bucket whose scan has no interval.
DEFAULT_BUCKET_WIDTH = timedelta(hours=1)
#: The widest bucket a scan can write (``ScanInterval.w1``). Queries look back
#: ``window + MAX_BUCKET_WIDTH`` so an overlapping weekly bucket is in the rows.
MAX_BUCKET_WIDTH = timedelta(weeks=1)


def bucket_width(interval: str | None) -> timedelta:
    return scan_interval_to_timedelta(interval) or DEFAULT_BUCKET_WIDTH


def lookback_start(now: datetime, window: timedelta) -> datetime:
    """The earliest bucket start a window query must fetch."""
    return to_utc(now) - window - MAX_BUCKET_WIDTH


def window_volume(
    rows: Iterable[tuple[uuid.UUID, datetime, int, str | None]],
    *,
    now: datetime,
    window: timedelta,
    since: dict[uuid.UUID, datetime] | None = None,
) -> dict[uuid.UUID, int]:
    """Sum ``count`` per event for buckets overlapping ``(now - window, now]``.

    ``rows`` are ``(event_id, bucket_start, count, scan_interval)``. ``since``
    excludes buckets ending at or before ``since[event_id]``, so pre-sunset
    traffic does not count against a deprecated event.
    """
    now_utc = to_utc(now)
    window_start = now_utc - window
    totals: dict[uuid.UUID, int] = {}
    for event_id, bucket, count, interval in rows:
        if count <= 0:
            continue
        start = to_utc(bucket)
        end = start + bucket_width(interval)
        if start > now_utc or end <= window_start:
            continue
        cutoff = since.get(event_id) if since else None
        if cutoff is not None and end <= to_utc(cutoff):
            continue
        totals[event_id] = totals.get(event_id, 0) + int(count)
    return totals


def prorated_window_volume(
    rows: Iterable[tuple[uuid.UUID, datetime, int, str | None]],
    *,
    now: datetime,
    window: timedelta,
) -> dict[uuid.UUID, float]:
    """Sum volume per event inside ``(now - window, now]``, prorating the oldest bucket.

    Only the share of a bucket's span after the window start counts, because the whole
    bucket would inflate the average. A bucket in progress is not prorated at ``now``:
    it holds only arrived traffic. A bucket that starts after ``now`` is left out.
    """
    now_utc = to_utc(now)
    window_start = now_utc - window
    totals: dict[uuid.UUID, float] = {}
    for event_id, bucket, count, interval in rows:
        if count <= 0:
            continue
        start = to_utc(bucket)
        width = bucket_width(interval)
        end = start + width
        if start > now_utc:
            continue
        overlap = end - max(start, window_start)
        if overlap <= timedelta(0) or width <= timedelta(0):
            continue
        fraction = min(1.0, overlap / width)
        totals[event_id] = totals.get(event_id, 0.0) + int(count) * fraction
    return totals


def daily_average(total: float, window: timedelta = ADOPTION_WINDOW) -> float:
    """``total`` spread over the window's days, rounded to one decimal."""
    days = window / timedelta(days=1)
    return round(total / days, 1) if days > 0 else 0.0


def adoption_ratio(old_daily: float, new_daily: float) -> float | None:
    """Return ``new_daily / old_daily`` rounded to two decimals.

    Values above 1 mean the successor exceeds the old event's volume. Returns
    ``None`` when ``old_daily <= 0`` because the ratio is undefined.
    """
    if old_daily <= 0:
        return None
    return round(new_daily / old_daily, 2)
