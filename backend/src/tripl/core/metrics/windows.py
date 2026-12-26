"""Time-window alignment, chunking, and manual backfill bounds for metric collection."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from tripl.core.bucketing import EPOCH, WEEK_ORIGIN, floor_to_bucket, to_utc
from tripl.core.intervals import get_interval

if TYPE_CHECKING:
    from tripl.models.metric_definition import MetricDefinition

logger = logging.getLogger(__name__)

# First-collection lookback for fact / sql metrics in interval buckets.
DEFAULT_COLLECTION_BUCKETS = 30

# Manual "collect now" backfill bounds.
MANUAL_COLLECT_BACKFILL_BUCKETS = 48
MANUAL_COLLECT_MAX_WINDOW = timedelta(days=30)

_WEEK = timedelta(weeks=1)


def floor_to_interval(dt: datetime, delta: timedelta) -> datetime:
    """Floor a datetime to the start of its bucket on the contract's grid.

    MUST agree with :func:`tripl.core.bucketing.floor_to_bucket` for every interval,
    or a window bound splits a warehouse bucket: weeks bin from
    ``WEEK_ORIGIN`` (Monday) and all other intervals from ``EPOCH``.
    """
    origin = WEEK_ORIGIN if delta % _WEEK == timedelta(0) else EPOCH
    if dt.tzinfo is None:
        origin = origin.replace(tzinfo=None)
    return origin + ((dt - origin) // delta) * delta


def ceil_to_interval(dt: datetime, delta: timedelta) -> datetime:
    """Ceil a datetime to the next interval boundary on the contract's grid."""
    floored = floor_to_interval(dt, delta)
    if floored == dt:
        return floored
    return floored + delta


def parse_task_datetime(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string as aware UTC; malformed text raises ValueError."""
    return to_utc(datetime.fromisoformat(value))


def iter_window_chunks(
    time_from: datetime,
    time_to: datetime,
    *,
    interval_delta: timedelta,
    chunk_interval_code: str | None,
) -> list[tuple[datetime, datetime]]:
    """Split ``[time_from, time_to)`` into sub-windows of whole buckets.

    The caller must pass bounds already on the bucket grid (:func:`floor_to_interval` /
    :func:`ceil_to_interval`); otherwise a bucket is split across two chunks and the
    later one overwrites it with a partial value.
    """
    if chunk_interval_code is None or time_from >= time_to:
        return [(time_from, time_to)]

    chunk_delta = get_interval(chunk_interval_code).delta
    buckets_per_chunk = max(1, int(chunk_delta // interval_delta))
    step = interval_delta * buckets_per_chunk

    chunks: list[tuple[datetime, datetime]] = []
    cursor = time_from
    while cursor < time_to:
        chunk_to = min(cursor + step, time_to)
        chunks.append((cursor, chunk_to))
        cursor = chunk_to
    return chunks


def compute_manual_collect_window(interval_code: str) -> tuple[datetime, datetime]:
    """Resolve the ``[from, to)`` backfill window for a manual single-metric collect."""
    delta = get_interval(interval_code).delta
    time_to = floor_to_bucket(datetime.now(UTC), interval_code)
    max_buckets = max(1, int(MANUAL_COLLECT_MAX_WINDOW / delta))
    buckets = min(MANUAL_COLLECT_BACKFILL_BUCKETS, max_buckets)
    time_from = time_to - delta * buckets
    return time_from, time_to


def batch_chunk_interval_code(definitions: Sequence[MetricDefinition]) -> str | None:
    """Smallest ``replay_chunk_interval`` configured across a metric batch, or None.

    The smallest, so no member's query is wider than the chunk it asked for; an
    unknown code is skipped so one bad config never aborts the batch.
    """
    codes = {definition.replay_chunk_interval for definition in definitions}
    deltas: list[tuple[str, timedelta]] = []
    for code in codes:
        if not code:
            continue
        try:
            deltas.append((code, get_interval(code).delta))
        except ValueError:
            logger.warning("Ignoring unknown replay_chunk_interval %r in batch", code)
    if not deltas:
        return None
    return min(deltas, key=lambda item: item[1])[0]
