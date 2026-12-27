"""How far a metric's source grid has actually been collected.

Three places need this answer and MUST agree on it: the scheduler deciding
whether a metric is due, the worker resolving the window to resume from, and the
API reporting ``next_collection_at`` / ``collection_due``. Were they to disagree,
a metric could look due forever, or resume from the wrong point while the UI
claimed it was current. They all read it from here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from tripl.core.bucketing import floor_to_bucket, to_utc


def collection_progress_to(
    *,
    last_bucket: datetime | None,
    watermark: datetime | None,
    delta: timedelta,
) -> datetime | None:
    """Exclusive upper bound of the source grid a metric has already collected.

    Takes the later of ``last_bucket + delta`` and ``watermark`` (written even on
    empty runs so empty metrics are not re-dispatched every tick). ``None`` means
    never collected: due now, using default backfill.
    """
    value_progress_to = to_utc(last_bucket) + delta if last_bucket is not None else None
    watermark_to = to_utc(watermark) if watermark is not None else None
    return max(
        (candidate for candidate in (value_progress_to, watermark_to) if candidate is not None),
        default=None,
    )


def latest_settled_at(now: datetime, interval: str, settling: timedelta) -> datetime:
    """Instant when the newest bucket settled as of ``now`` became scoreable.

    A monitored fact/SQL metric whose ``last_collected_at`` predates this moment
    was collected before its newest bucket finished settling, so it is due for a
    second pass that scores and alerts on it without waiting a full interval.
    """
    return floor_to_bucket(to_utc(now) - settling, interval) + settling
