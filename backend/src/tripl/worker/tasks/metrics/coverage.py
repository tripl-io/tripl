"""Compute the time-grid buckets covered by a scan config's completed collections.

Kept as a pure leaf (models and timestamp helper) so both the orchestrator and
the detector can import it without an import cycle.

Contract: every bucket returned here and every bound compared against it is
tz-aware UTC. Producers must call ``to_utc`` on entry (``event_metrics.bucket``
is aware on PostgreSQL and naive on SQLite), because
``anomaly_detector.expand_series`` checks ``bucket not in covered`` via set
membership where naive and aware datetimes never match and silently under-report
coverage. Consumers in ``detect._load_*_points`` must normalize with ``to_utc``.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.bucketing import to_utc
from tripl.core.metrics.windows import parse_task_datetime
from tripl.models.event_metric import EventMetric
from tripl.models.scan_job import ScanJob, ScanJobStatus


def covered_buckets_from_scan_jobs(
    session: Session,
    *,
    scan_config_id: uuid.UUID,
    delta: timedelta,
    history_from: datetime,
    current_window: tuple[datetime, datetime] | None = None,
    presence_before: datetime | None = None,
) -> set[datetime]:
    """Return tz-aware UTC buckets covered by completed collections on the interval grid.

    The detector drops uncovered gaps instead of zero-filling them, so bound history by time, never
    by row count: older real zeros would leave the baseline. ``current_window`` covers zeros this
    run just saw, with no row or completed job yet. Without a collection, pass ``presence_before``.
    """
    # The three values that ENTER from the caller, stamped once here so nothing
    # below this line has to ask what backend or clock they came from.
    history_from = to_utc(history_from)
    if presence_before is not None:
        present_before = to_utc(presence_before)
    elif current_window is not None:
        present_before = to_utc(current_window[1])
    else:
        msg = "covered_buckets_from_scan_jobs needs current_window or presence_before"
        raise ValueError(msg)

    windows: list[tuple[datetime, datetime]] = []
    if current_window is not None:
        windows.append((to_utc(current_window[0]), to_utc(current_window[1])))
    summaries = session.execute(
        select(ScanJob.result_summary).where(
            ScanJob.scan_config_id == scan_config_id,
            ScanJob.status == ScanJobStatus.completed.value,
            ScanJob.created_at >= history_from,
        )
    ).scalars()
    for summary in summaries:
        if not isinstance(summary, dict):
            continue
        raw_from = summary.get("time_from")
        raw_to = summary.get("time_to")
        if not isinstance(raw_from, str) or not isinstance(raw_to, str):
            continue
        try:
            window_from = parse_task_datetime(raw_from)
            window_to = parse_task_datetime(raw_to)
        # result_summary is free-form JSON, so a recorded bound can be malformed
        # (ValueError) or not a string at all (TypeError).
        except ValueError, TypeError:
            continue
        if window_from < window_to:
            windows.append((window_from, window_to))

    covered: set[datetime] = set()
    for window_from, window_to in windows:
        bucket = window_from
        # The ``created_at`` filter above does not bound this loop on its own: a
        # replay job has a recent created_at and a multi-year recorded window.
        # Advance in whole ``delta`` steps so every emitted bucket stays on the
        # grid the unbounded loop produced; the horizon itself need not sit on
        # that grid (the slack is a flat day, a weekly grid is not), so round the
        # step count UP rather than letting floor division land below it.
        if bucket < history_from:
            steps = (history_from - bucket) // delta
            if bucket + delta * steps < history_from:
                steps += 1
            bucket += delta * steps
        while bucket < window_to:
            covered.add(bucket)
            bucket += delta

    present_buckets = session.execute(
        select(EventMetric.bucket)
        .where(
            EventMetric.scan_config_id == scan_config_id,
            EventMetric.bucket >= history_from,
            EventMetric.bucket < present_before,
        )
        .distinct()
    ).scalars()
    # The one read whose awareness is decided by the BACKEND rather than by this
    # process: timestamptz on PostgreSQL, naive on SQLite. Stamped on the way in
    # so the union is homogeneous on both.
    covered.update(to_utc(bucket) for bucket in present_buckets if bucket is not None)
    return covered
