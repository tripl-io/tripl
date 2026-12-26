"""Bucket and numeric value coercion for warehouse metric rows."""

from __future__ import annotations

from datetime import datetime
from typing import cast

from tripl.core.bucketing import floor_to_bucket
from tripl.core.metrics.windows import parse_task_datetime

# Default projected value column for ``sql`` metrics.
SQL_VALUE_COLUMN = "value"

# Default column for the ``per_distinct_user`` denominator when config omits one.
DEFAULT_USER_ID_COLUMN = "user_id"


def coerce_value(raw: object) -> float:
    """Coerce a warehouse aggregate cell to ``float`` (ints, Decimals, strings)."""
    return float(cast("float | int | str", raw))


def coerce_bucket(raw: object, interval_code: str) -> datetime:
    """Coerce a projected time cell to an interval-floored aware UTC datetime."""
    dt = raw if isinstance(raw, datetime) else parse_task_datetime(str(raw))
    return floor_to_bucket(dt, interval_code)
