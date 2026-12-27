"""Shared future-instant guard for mute and snooze request schemas.

Used by inbox mute (single and bulk) and schema/variable-value drift snooze
(matching ``mute_monitor``). Rejects deadlines already in the past so callers
do not get a 200 whose read-time lapse immediately leaves the item open.
Read-time lapse itself stays unchanged for deadlines that expire later.

``EventCommentActionRequest.snoozed_until`` is intentionally excluded because
comment threads expose and evaluate lapsed snoozes immediately on read. Naive
datetimes are coerced to UTC via ``to_utc`` before comparing with ``now(UTC)``.
"""

from __future__ import annotations

from datetime import UTC, datetime

from tripl.core.bucketing import to_utc

__all__ = ["require_future_instant"]


def require_future_instant(value: datetime, *, field_name: str) -> datetime:
    """Normalize ``value`` to UTC and raise ``ValueError`` if it is not in the future.

    Called from ``@model_validator(mode="after")`` where ``loc`` is ``["body"]``,
    so ``field_name`` is interpolated into the error message to identify the field.
    """
    # Normalize before comparing so naive inputs cannot raise TypeError.
    instant = to_utc(value)
    # Use ``<=`` to match ``mute_monitor``: an already-now deadline has zero duration.
    if instant <= datetime.now(UTC):
        raise ValueError(f"{field_name} must be in the future")
    return instant
