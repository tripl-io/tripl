"""Does the stored anomaly series still flag what a delivery said?

A delivered item keeps its own numbers, direction, bucket and detection time
(``AlertDeliveryItem``). The anomaly series behind it does not: the detector
deletes and rewrites its rows for the whole evaluation window on every
collection, so late data or a longer history can clear a bucket that was
already delivered. Without this check the incident page showed the delivered
row beside a chart whose point was no longer marked, and nothing said which of
the two to believe.

The answer is per item:

* ``True``: a stored anomaly for the same scope, bucket and direction exists;
* ``False``: none exists any more, and the bucket is recent enough that a
  missing row means a re-score cleared it;
* ``None``: the scope has no stored anomaly series (drifts, release
  regressions, freshness, lifecycle), the bucket is past the retention
  horizon, where rows are aged out whatever their verdict, or a re-score now
  flags the bucket the other way round. That last one is neither answer: the
  bucket is still an anomaly, so "no longer flagged" would be wrong, but not
  the one that was delivered.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.bucketing import to_utc
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.domain_enums import MetricScopeType
from tripl.models.metric_anomaly import ANOMALY_RETENTION_DAYS, MetricAnomaly

# The scopes whose verdicts live in ``metric_anomalies``. A ``metric`` scope is
# project-global there (NULL scan config); the other three are per config.
_SERIES_SCOPES = frozenset(
    {
        MetricScopeType.project_total.value,
        MetricScopeType.event_type.value,
        MetricScopeType.event.value,
        MetricScopeType.metric.value,
    }
)
_PROJECT_GLOBAL_SCOPE = MetricScopeType.metric.value

_Key = tuple[uuid.UUID | None, str, str, datetime]


def _key_of(
    scan_config_id: uuid.UUID | None,
    scope_type: str,
    scope_ref: str,
    bucket: datetime,
) -> _Key:
    partition = None if scope_type == _PROJECT_GLOBAL_SCOPE else scan_config_id
    return (partition, scope_type, scope_ref, to_utc(bucket))


async def still_flagged_by_item(
    session: AsyncSession,
    scan_config_id: uuid.UUID,
    items: Sequence[AlertDeliveryItem],
    *,
    now: datetime | None = None,
) -> dict[uuid.UUID, bool | None]:
    """``{item id: still flagged?}`` for one delivery's items (see the module)."""
    horizon = (now or datetime.now(UTC)) - timedelta(days=ANOMALY_RETENTION_DAYS)
    checkable = [
        item
        for item in items
        if item.scope_type in _SERIES_SCOPES
        and item.bucket is not None
        and to_utc(item.bucket) >= horizon
    ]
    result: dict[uuid.UUID, bool | None] = {item.id: None for item in items}
    if not checkable:
        return result
    refs = sorted({item.scope_ref for item in checkable})
    buckets = sorted({to_utc(item.bucket) for item in checkable})
    rows = (
        await session.execute(
            select(
                MetricAnomaly.scan_config_id,
                MetricAnomaly.scope_type,
                MetricAnomaly.scope_ref,
                MetricAnomaly.bucket,
                MetricAnomaly.direction,
            ).where(
                MetricAnomaly.scope_ref.in_(refs),
                MetricAnomaly.bucket.in_(buckets),
                or_(
                    MetricAnomaly.scan_config_id == scan_config_id,
                    MetricAnomaly.scan_config_id.is_(None),
                ),
            )
        )
    ).all()
    stored: dict[_Key, set[str]] = {}
    for partition, scope_type, scope_ref, bucket, direction in rows:
        stored.setdefault(_key_of(partition, scope_type, scope_ref, bucket), set()).add(direction)
    for item in checkable:
        directions = stored.get(
            _key_of(scan_config_id, item.scope_type, item.scope_ref, item.bucket), set()
        )
        if item.direction in directions:
            result[item.id] = True
        elif directions:
            result[item.id] = None
        else:
            result[item.id] = False
    return result
