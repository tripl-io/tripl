"""Notification eligibility for hourly counts. Never remove a detector row."""

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from math import sqrt
from statistics import median
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from tripl.core.analyzers.anomaly_detector import (
        AnomalyDetectionSettings,
        DetectionResult,
        SeriesPoint,
    )

HOUR = timedelta(hours=1)
IMMEDIATE = "immediate"
UNCONFIRMED = "unconfirmed"
NEXT_HOUR = "next_hour"


def awaiting_confirmation(candidate: object) -> bool:
    # Drift and other non-volume candidates have no timing field.
    return getattr(candidate, "notification_timing", None) == UNCONFIRMED


class _Bucketed(Protocol):
    @property
    def bucket(self) -> datetime: ...


def notification_bucket(candidate: _Bucketed) -> datetime:
    bucket = candidate.bucket
    if getattr(candidate, "notification_timing", None) == NEXT_HOUR:
        return bucket + HOUR
    return bucket


def weekly_noise(at_lag: Callable[[int], float], expected: float, gate: float) -> float:
    """Robust spread from 13 days of weekly pairs around this hour (±2h).

    Require a majority of populated pairs. Scale weekly differences to a
    three-observation mean (two independent hours times three samples).
    """
    moves = []
    for day in range(1, 14):
        for offset in range(-2, 3):
            lag = day * 24 + offset
            x, y = at_lag(lag), at_lag(lag + 168)
            if min(x, y) >= max(1, gate):
                moves.append(2 * (x - y) / (x + y))
    if len(moves) * 2 < 13 * 5:
        return 0.0
    center = median(moves)
    scatter = 1.4826 * median(abs(v - center) for v in moves)
    return scatter * expected / sqrt(6)


def notification_timings(
    points: Sequence[SeriesPoint],
    result: DetectionResult,
    interval: timedelta,
    settings: AnomalyDetectionSettings,
) -> dict[datetime, str]:
    """Recompute from settled neighbours during the normal trailing rewrite.

    Only exceptions to immediate delivery are returned. The original hour
    remains the incident identity even when the next hour confirms it.
    """
    if interval != HOUR or not points or not result.anomalies:
        return {}
    counts = {p.bucket: p.count for p in points}
    start = min(counts)
    bands = {b.bucket: b for b in result.baselines}
    sigma = settings.sigma_threshold

    def supports(bucket: datetime, delta: float) -> bool:
        band = bands.get(bucket)
        if not band or band.unflagged_reason or band.effective_stddev <= 0 or bucket not in counts:
            return False
        move = counts[bucket] - band.expected_count
        return move * delta > 0 and abs(move) >= sigma / 2 * band.effective_stddev

    flagged = {a.bucket for a in result.anomalies}
    timings = {}
    for row in result.anomalies:
        t = row.bucket
        delta = row.actual_count - row.expected_count
        if (
            row.kind != "phase"
            or t - start < timedelta(weeks=3)
            or abs(delta) >= row.expected_count / 2
            or supports(t - HOUR, delta)
        ):
            continue

        def at_lag(lag: int, bucket: datetime = t) -> float:
            return counts.get(bucket - lag * HOUR, 0.0)

        noise = weekly_noise(
            at_lag,
            row.expected_count,
            settings.min_expected_count,
        )
        if abs(delta) < sigma * noise:
            # A fresh anomaly at the next hour already wins latest-per-scope.
            # Do not replay the older row as a second firing in simulation.
            timings[t] = (
                NEXT_HOUR if t + HOUR not in flagged and supports(t + HOUR, delta) else UNCONFIRMED
            )
    return timings
