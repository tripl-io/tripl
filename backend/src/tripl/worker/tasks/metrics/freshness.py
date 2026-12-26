"""Record source freshness facts on a scan config after collection.

``collect_metrics`` calls ``record_collection_freshness`` once the warehouse
read has finished and before anomaly detection, so the detector's hold and the
alerting layer's "data is late" candidate both see this run's facts.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func as sa_func
from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.bucketing import to_utc
from tripl.models.event_metric import EventMetric
from tripl.models.scan_config import ScanConfig
from tripl.schemas.scan_config import SourceFreshness
from tripl.services.scans.source_freshness import (
    advance_last_event_at,
    compute_freshness,
    load_settling_delay,
)


def newest_event_bucket(
    session: Session,
    config: ScanConfig,
    *,
    window_from: datetime,
    window_to: datetime,
) -> datetime | None:
    """Start of the newest non-empty bucket this run stored, ``None`` if none.

    Bounded to the run's window (``ix_event_metric_config_bucket`` serves it):
    ``last_event_at`` only moves forward, so nothing older can change it.
    """
    newest = session.execute(
        select(sa_func.max(EventMetric.bucket)).where(
            EventMetric.scan_config_id == config.id,
            EventMetric.bucket >= window_from,
            EventMetric.bucket < window_to,
            EventMetric.count > 0,
        )
    ).scalar()
    return to_utc(newest) if newest is not None else None


def _may_advance_watermark(
    current: datetime | None, *, window_to: datetime, is_replay: bool
) -> bool:
    """Whether this run may move ``last_event_at`` (see ``record_collection_freshness``)."""
    if not is_replay:
        return True
    if current is None:
        return False
    return to_utc(window_to) > to_utc(current)


def live_judgement_clock(
    *,
    window_opened_at: datetime,
    window_to: datetime,
    collected_at: datetime,
) -> datetime:
    """Return a live run's freshness judgement clock, clamped to ``[window_to, collected_at]``.

    Uses ``window_opened_at`` so runs are not judged against buckets closed after
    ``window_to`` (false "late" holds under zero settling), while clamping above
    ``window_to`` still catches a missing latest bucket. Replays use ``collected_at``.
    """
    return min(to_utc(collected_at), max(to_utc(window_opened_at), to_utc(window_to)))


def record_collection_freshness(
    session: Session,
    config: ScanConfig,
    *,
    window_from: datetime,
    window_to: datetime,
    collected_at: datetime,
    is_replay: bool,
    judged_at: datetime | None = None,
) -> SourceFreshness:
    """Update ``last_event_at`` and ``last_collection_at`` and return freshness.

    A live run may advance ``last_event_at``. A replay may only when a watermark
    exists and the replay's window ends after it, so a backfill of old data cannot
    hide a late feed. Only a live run updates ``last_collection_at``. Nothing is
    committed here: the caller's next commit saves both columns.
    """
    if _may_advance_watermark(config.last_event_at, window_to=window_to, is_replay=is_replay):
        observed = newest_event_bucket(
            session, config, window_from=window_from, window_to=window_to
        )
        config.last_event_at = advance_last_event_at(config.last_event_at, observed)
    if not is_replay:
        config.last_collection_at = to_utc(collected_at)
    return compute_freshness(
        config,
        collected_at if judged_at is None else judged_at,
        settling=load_settling_delay(session, config.project_id),
    )
