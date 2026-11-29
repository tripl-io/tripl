"""Facts the AI note needs before it may call anything "a common failure".

A digest note was once written from the alert lines alone. It read five lines
about one rarely used event (zero in one hour, a burst of hundreds in another)
next to a real rise in a few unrelated events, and called the lot "a common
failure, a restart or a re-send" of the whole stream. Two facts would have
stopped it: every one of those five incidents had been delivered dozens of
times since the summer, and the stream itself had no gap at all.

So the prompt gets both, computed here rather than left to the model:

* each item's incident history, from what the item snapshotted when it was
  minted (``AlertDeliveryItem.group_prior_deliveries``), and
* the total of each item's parent series at the alerted bucket, with the same
  bucket a week earlier beside it, read from the stored event counts.

Both are best-effort: a lookup that fails leaves the prompt as it was.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta, tzinfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.alert_templates import plain_alert_number
from tripl.alert_timeline import is_recurring
from tripl.anomaly_context import SCOPE_EVENT, SCOPE_EVENT_TYPE
from tripl.core.bucketing import to_utc
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType

logger = logging.getLogger(__name__)

# The comparison point for a stream total. A week, because the detector's own
# phase is the hour of the week: the same hour a week earlier is the nearest
# bucket that the stream's daily and weekly rhythm say should look alike.
STREAM_TOTAL_COMPARE = timedelta(days=7)
# How many (parent, bucket) totals the prompt quotes. A digest of forty lines
# spread over a day has at most a couple of dozen distinct pairs; past this the
# block stops being read.
STREAM_TOTAL_MAX_LINES = 12

RECURRING_GUIDANCE = (
    "Items with an incident history were delivered before, some of them many times "
    "over weeks. Treat a recurring item as the usual behaviour of that scope unless its "
    "numbers are unusual even for it, and say which items are new. Do not describe "
    "several items as one common failure (an outage, a restart, a re-send) unless the "
    "stream totals show the whole stream moved."
)
STREAM_TOTALS_GUIDANCE = (
    "A stream total close to its value a week earlier means the stream as a whole "
    "kept flowing at those times, whatever the single items did."
)


def _date(moment: datetime, zone: tzinfo) -> str:
    return f"{to_utc(moment).astimezone(zone):%Y-%m-%d}"


def history_clause(item: AlertDeliveryItem, zone: tzinfo) -> str:
    """ ", incident history: delivered 34 times before, first on 2026-08-08".

    ", incident history: first delivery" for a new incident; "" for a row from
    before the history was recorded, which says nothing either way.
    """
    if item.group_prior_deliveries is None:
        return ""
    if not is_recurring(item):
        return ", incident history: first delivery"
    count = item.group_prior_deliveries
    text = f", incident history: delivered {count} {'time' if count == 1 else 'times'} before"
    if item.group_first_delivered_at is not None:
        text += f", first on {_date(item.group_first_delivered_at, zone)}"
    return text


def has_recurring(items: Sequence[AlertDeliveryItem]) -> bool:
    return any(is_recurring(item) for item in items)


def _parse_uuid(value: str | None) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


# (parent label, event type id or None for the whole project, UTC bucket)
_TotalKey = tuple[str, uuid.UUID | None, datetime]


def _parents(session: Session, items: Sequence[AlertDeliveryItem]) -> list[_TotalKey]:
    """The parent series of each event and event-type item, in item order, unique.

    An event's parent is its event type; an event type's is the project's
    whole stream. Other scopes have no stored parent series.
    """
    type_ids = {
        item.event_type_id
        for item in items
        if item.scope_type == SCOPE_EVENT and item.event_type_id is not None
    }
    names: dict[uuid.UUID, str] = {}
    if type_ids:
        names = {
            row_id: name
            for row_id, name in session.execute(
                select(EventType.id, EventType.name).where(EventType.id.in_(type_ids))
            ).all()
        }
    keys: list[_TotalKey] = []
    seen: set[tuple[uuid.UUID | None, datetime]] = set()
    for item in items:
        if item.bucket is None:
            continue
        bucket = to_utc(item.bucket)
        if item.scope_type == SCOPE_EVENT and item.event_type_id is not None:
            parent: uuid.UUID | None = item.event_type_id
            label = f"event type {names.get(item.event_type_id, str(item.event_type_id))}"
        elif item.scope_type == SCOPE_EVENT_TYPE and _parse_uuid(item.scope_ref) is not None:
            parent = None
            label = "all event types"
        else:
            continue
        if (parent, bucket) in seen:
            continue
        seen.add((parent, bucket))
        keys.append((label, parent, bucket))
    return keys


def _totals(
    session: Session,
    scan_config_id: uuid.UUID,
    buckets: set[datetime],
) -> dict[tuple[uuid.UUID, datetime], int]:
    """Stored event-type counts of one scan config at ``buckets``."""
    if not buckets:
        return {}
    rows = session.execute(
        select(EventMetric.event_type_id, EventMetric.bucket, EventMetric.count).where(
            EventMetric.scan_config_id == scan_config_id,
            EventMetric.event_id.is_(None),
            EventMetric.event_type_id.is_not(None),
            EventMetric.bucket.in_(sorted(buckets)),
        )
    ).all()
    return {
        (type_id, to_utc(bucket)): int(count)
        for type_id, bucket, count in rows
        if type_id is not None
    }


def stream_total_lines(
    session: Session,
    scan_config_id: uuid.UUID,
    items: Sequence[AlertDeliveryItem],
    zone: tzinfo,
) -> list[str]:
    """The prompt's "stream totals" block, or nothing when none is stored.

    One query for every bucket and the same bucket a week earlier. A total is
    left out when the alerted bucket has none stored; "no data" for the week
    before is said, since a missing comparison is itself worth knowing.
    """
    keys = _parents(session, items)[:STREAM_TOTAL_MAX_LINES]
    if not keys:
        return []
    buckets = {bucket for _label, _parent, bucket in keys}
    counts = _totals(session, scan_config_id, buckets | {b - STREAM_TOTAL_COMPARE for b in buckets})

    def total(parent: uuid.UUID | None, bucket: datetime) -> int | None:
        if parent is not None:
            return counts.get((parent, bucket))
        values = [count for (_type, at), count in counts.items() if at == bucket]
        return sum(values) if values else None

    lines: list[str] = []
    for label, parent, bucket in keys:
        now_total = total(parent, bucket)
        if now_total is None:
            continue
        before = total(parent, bucket - STREAM_TOTAL_COMPARE)
        before_text = "no data" if before is None else plain_alert_number(before)
        lines.append(
            f"- {label} at {to_utc(bucket).astimezone(zone):%Y-%m-%d %H:%M}: "
            f"{plain_alert_number(now_total)} (a week earlier: {before_text})"
        )
    if not lines:
        return []
    return [
        "",
        "Stream totals at the alerted buckets (the series each item is part of):",
        *lines,
        STREAM_TOTALS_GUIDANCE,
    ]


def grounding_lines(
    session: Session | None,
    scan_config_id: uuid.UUID | None,
    items: Sequence[AlertDeliveryItem],
    zone: tzinfo,
) -> list[str]:
    """The stream totals and the recurring guidance, for the end of the prompt."""
    lines: list[str] = []
    if session is not None and scan_config_id is not None:
        try:
            lines.extend(stream_total_lines(session, scan_config_id, items, zone))
        except Exception:  # noqa: BLE001
            logger.warning("Stream totals for the AI explanation failed", exc_info=True)
    if has_recurring(items):
        lines.extend(["", RECURRING_GUIDANCE])
    return lines
