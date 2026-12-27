"""Clamp demo collection windows to hours the demo warehouse actually holds.

Hours past retention read empty and would be scored as zeros. A bucket past
``written_through`` is half written and would be scored as a drop. Buckets outside
the clamped window stay uncovered, which the detector reads as missing data.
:func:`clamp_demo_window_start` advances the start to the oldest retained hour
(PostgreSQL: ``warehouse_status().oldest``; in-memory:
``DEMO_WAREHOUSE_RETENTION_DAYS`` before now so both engines match).
:func:`clamp_demo_window_end` pulls the end back to ``written_through`` on
PostgreSQL (no ingestion settling; in-memory answers whole hours).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from tripl.config import settings
from tripl.core.bucketing import floor_to_bucket, to_utc
from tripl.core.demo_warehouse.status import warehouse_status
from tripl.core.errors import CollectionError
from tripl.core.intervals import get_interval


def demo_warehouse_horizon(now: datetime) -> datetime:
    """The oldest instant the demo warehouse holds at ``now`` (aware UTC)."""
    status = warehouse_status()
    if status.engine == "postgres" and status.oldest is not None:
        return to_utc(status.oldest)
    hour = to_utc(now).replace(minute=0, second=0, microsecond=0)
    return hour - timedelta(days=settings.demo_warehouse_retention_days)


def clamp_demo_window_start(
    time_from: datetime,
    time_to: datetime,
    *,
    interval_code: str,
    now: datetime,
) -> datetime:
    """``time_from``, moved forward to the warehouse horizon when it reaches past it.

    The clamped start is rounded UP to the config's grid, so it stays a bucket
    boundary inside the retained data. Raises :class:`CollectionError` when nothing
    of the window is left, rather than collecting an empty window as zeros.
    """
    horizon = demo_warehouse_horizon(now)
    start = to_utc(time_from)
    if start >= horizon:
        return time_from
    floored = floor_to_bucket(horizon, interval_code)
    clamped = floored if floored == horizon else floored + get_interval(interval_code).delta
    if clamped >= to_utc(time_to):
        msg = (
            f"the demo warehouse holds data from {horizon:%Y-%m-%d %H:%M} UTC only; "
            "nothing of this window is left to collect."
        )
        raise CollectionError(msg)
    # Hand the bound back in the awareness it arrived in (naive on SQLite).
    return clamped if time_from.tzinfo is not None else clamped.replace(tzinfo=None)


def clamp_demo_window_end(
    time_from: datetime,
    time_to: datetime,
    *,
    interval_code: str,
) -> datetime:
    """Pull ``time_to`` back to the last bucket the PostgreSQL writer completed.

    Floors ``written_through`` to the interval grid so partial buckets are not
    collected. Raises :class:`CollectionError` if no complete bucket remains.
    """
    status = warehouse_status()
    if status.engine != "postgres" or status.written_through is None:
        return time_to
    complete = floor_to_bucket(to_utc(status.written_through), interval_code)
    end = to_utc(time_to)
    if complete >= end:
        return time_to
    if complete <= to_utc(time_from):
        msg = (
            f"the demo warehouse is written through {status.written_through:%Y-%m-%d %H:%M} UTC "
            "only; this window is collected once the writer has caught up."
        )
        raise CollectionError(msg)
    return complete if time_to.tzinfo is not None else complete.replace(tzinfo=None)
