"""No false "drop" after a multi-hour spike.

The per-bucket expectation scales with the mean of the trailing day, so a
spike lasting several hours inflated the expectation of every bucket in the
day after it, and the ordinary return to normal read as a run of drops. These
tests replay the production geometry (hourly, sigma 4, min_expected_count 50,
504 buckets of history, a 30-bucket window, 2 settling buckets) on a daily
shape with seeded Poisson-scale noise.

Two passes matter for a bucket after the spike: one whose window still holds
the spike, and the LAST pass to rewrite it, where it is the oldest bucket in a
window that slid one bucket per collection — the spike is then outside the
window but still inside the level the bucket is judged against.
"""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta

import pytest

from tripl.core.analyzers.anomaly_detector import (
    AnomalyDetectionSettings,
    DetectedAnomaly,
    SeriesPoint,
    detect_anomalies,
)

_SETTINGS = AnomalyDetectionSettings(
    baseline_window_buckets=14,
    min_history_buckets=7,
    sigma_threshold=4.0,
    min_expected_count=50,
)
_HISTORY = 504
_WINDOW = 30
_SETTLING = 2
_INTERVAL = timedelta(hours=1)
# Three weeks of history, the spike starting mid-morning.
_SPIKE_START = 24 * 21 + 10


def _bucket(hour: int) -> datetime:
    return datetime(2026, 3, 2, tzinfo=UTC) + timedelta(hours=hour)


def _rate(hour: int, base: float) -> float:
    """``base`` at the afternoon peak, a fifth of it in the small hours."""
    return base * (0.6 - 0.4 * math.cos(2 * math.pi * ((hour % 24) - 3) / 24))


def _counts(
    *,
    seed: int,
    total: int,
    spike_hours: int,
    spike_factor: float,
    after_factor: float = 1.0,
    base: float = 400.0,
) -> list[float]:
    """A daily shape with noise of Poisson scale: a spike of ``spike_hours`` at
    ``spike_factor``, then ``after_factor`` of normal from its end on."""
    rng = random.Random(seed)
    counts = []
    for hour in range(total):
        rate = _rate(hour, base)
        if _SPIKE_START <= hour < _SPIKE_START + spike_hours:
            rate *= spike_factor
        elif hour >= _SPIKE_START + spike_hours:
            rate *= after_factor
        counts.append(float(max(0, round(rng.gauss(rate, math.sqrt(rate))))))
    return counts


def _pass(counts: list[float], *, end: int) -> list[DetectedAnomaly]:
    """One collection pass ending (exclusive) at hour ``end``."""
    return detect_anomalies(
        [
            SeriesPoint(bucket=_bucket(hour), count=counts[hour])
            for hour in range(end - _HISTORY, end)
        ],
        interval=_INTERVAL,
        evaluation_start=_bucket(end - _WINDOW),
        evaluation_end=_bucket(end),
        settings=_SETTINGS,
        settling_buckets=_SETTLING,
    ).anomalies


def _hours(rows: list[DetectedAnomaly], direction: str) -> list[int]:
    return [
        (row.bucket - _bucket(_SPIKE_START)) // _INTERVAL
        for row in rows
        if row.direction == direction
    ]


@pytest.mark.parametrize(("spike_hours", "spike_factor"), [(6, 3.0), (3, 2.0), (3, 3.0)])
@pytest.mark.parametrize("seed", [0, 1])
def test_spike_is_flagged_and_the_return_to_normal_is_not_a_drop(
    seed: int, spike_hours: int, spike_factor: float
) -> None:
    spike_end = _SPIKE_START + spike_hours
    counts = _counts(
        seed=seed, total=spike_end + _WINDOW, spike_hours=spike_hours, spike_factor=spike_factor
    )

    # The window holds the spike and the day after it.
    holding = _pass(counts, end=_SPIKE_START + _WINDOW)
    assert _hours(holding, "spike") == list(range(spike_hours))
    assert _hours(holding, "drop") == []

    # The last pass to rewrite the first normal hour: the spike sits just
    # before the window, inside the level that hour is judged against.
    after = _pass(counts, end=spike_end + _WINDOW)
    assert _hours(after, "drop") == []


@pytest.mark.parametrize("seed", [0, 1])
def test_a_real_drop_after_a_spike_is_still_flagged(seed: int) -> None:
    """Removing the spike from the level must not hide a drop that is real: the
    scope falls to 30% of normal straight after a six-hour spike."""
    spike_hours = 6
    spike_end = _SPIKE_START + spike_hours
    counts = _counts(
        seed=seed,
        total=spike_end + _WINDOW,
        spike_hours=spike_hours,
        spike_factor=3.0,
        after_factor=0.3,
    )

    holding = _pass(counts, end=_SPIKE_START + _WINDOW)
    assert _hours(holding, "spike") == list(range(spike_hours))
    # Every hour of the first several after the spike is flagged as the drop it is.
    assert set(range(spike_hours, spike_hours + 6)) <= set(_hours(holding, "drop"))

    after = _pass(counts, end=spike_end + _WINDOW)
    assert set(range(spike_hours, spike_hours + 6)) <= set(_hours(after, "drop"))


@pytest.mark.parametrize("seed", [0, 1])
def test_the_recovery_after_a_dip_is_not_a_spike(seed: int) -> None:
    """The mirror image: five hours at 30% of normal deflate the level, and the
    return to normal must not read as a run of spikes."""
    dip_hours = 5
    dip_end = _SPIKE_START + dip_hours
    counts = _counts(seed=seed, total=dip_end + _WINDOW, spike_hours=dip_hours, spike_factor=0.3)

    holding = _pass(counts, end=_SPIKE_START + _WINDOW)
    assert _hours(holding, "drop") == list(range(dip_hours))
    assert _hours(holding, "spike") == []

    after = _pass(counts, end=dip_end + _WINDOW)
    assert _hours(after, "spike") == []
