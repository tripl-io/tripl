"""Canonical UTC time-window and bucket contract for every warehouse adapter.

Every adapter's dialect SQL must agree with :func:`floor_to_bucket` for the same UTC input:

- **UTC only.** Naive datetimes are assumed UTC; aware ones convert to UTC. Adapters pin
  session and column timezones to UTC so server timezones never shift buckets or hit DST.
- **Half-open windows.** ``time_from <= t < time_to`` so adjacent windows never double-count.
- **Sub-week anchor.** 15m, 1h, 6h, and 1d bin from :data:`EPOCH` (1970-01-01T00:00:00Z).
- **Monday weeks.** 1w bins from :data:`WEEK_ORIGIN` (1970-01-05T00:00:00Z, first Monday).
  Because 1970-01-01 was a Thursday, PostgreSQL ``date_bin`` and BigQuery ``*_BUCKET`` start
  on Thursday if given the epoch, so those adapters pass :data:`WEEK_ORIGIN` or
  ``WEEK(MONDAY)`` explicitly. ClickHouse ``toStartOfInterval(..., INTERVAL 1 WEEK)`` is
  Monday-aligned but returns ``Date`` instead of ``DateTime``, so the adapter wraps
  ``toDateTime(toMonday(...))`` to match the other intervals' return type.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from tripl.core.intervals import IntervalUnit, get_interval

#: Anchor for every sub-week bucket.
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

#: Anchor for week buckets: the first Monday at or after the epoch. 1970-01-01 was
#: a Thursday, so binning weeks straight off :data:`EPOCH` would start weeks on a
#: Thursday. Weeks start on Monday.
WEEK_ORIGIN = datetime(1970, 1, 5, tzinfo=UTC)


def to_utc(value: datetime) -> datetime:
    """Normalize a datetime to an aware UTC datetime.

    A naive datetime is *assumed* to be UTC and is stamped as such rather than
    being interpreted in the host's local timezone — the worker's TZ must never
    change which bucket a row lands in.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def optional_to_utc(value: datetime | None) -> datetime | None:
    """:func:`to_utc` for a nullable column: ``None`` passes through unchanged.

    For the readers of a ``muted_until`` / ``last_notified_at`` style column,
    where NULL carries its own meaning and must reach the caller as ``None``.
    """
    return None if value is None else to_utc(value)


def stored_bucket(value: object) -> datetime:
    """Convert a warehouse ``_bucket`` cell to the aware UTC ``datetime`` to store.

    A writer must store the bucket through this or ``coerce_bucket``: PostgreSQL reads a naive
    value in the database session's timezone, which can shift the bucket. ``datetime`` is
    tested before ``date`` because it is a subclass. Any other type raises, since column 0 is
    then not the bucket. For rows stored without this, see "BigQuery ``DATETIME`` is
    zone-less" in ``website/docs/develop/warehouse-parity.md``.
    """
    if isinstance(value, datetime):
        return to_utc(value)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    msg = f"Expected a bucket datetime in column 0, got {type(value).__name__}: {value!r}"
    raise TypeError(msg)


def bucket_origin(interval_code: str) -> datetime:
    """The anchor a given interval's buckets are measured from."""
    spec = get_interval(interval_code)
    return WEEK_ORIGIN if spec.unit is IntervalUnit.week else EPOCH


def floor_to_bucket(value: datetime, interval_code: str) -> datetime:
    """Floor a timestamp to the start of its bucket, in UTC.

    This is the definition every adapter's generated SQL is measured against.
    """
    spec = get_interval(interval_code)
    moment = to_utc(value)
    origin = bucket_origin(interval_code)
    elapsed: timedelta = moment - origin
    return origin + (elapsed // spec.delta) * spec.delta


def format_utc_literal(value: datetime) -> str:
    """Render a UTC timestamp for embedding in warehouse SQL.

    Includes ``+00:00`` so dialects do not interpret the literal in the session timezone.
    Preserves microseconds so half-open window bounds do not shift sub-second rows.
    """
    return to_utc(value).strftime("%Y-%m-%d %H:%M:%S.%f+00:00")
