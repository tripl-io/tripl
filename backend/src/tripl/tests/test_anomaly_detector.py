import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from math import exp, isclose, pi, sin, sqrt
from typing import Any

import pytest

from tripl.core.analyzers import anomaly_detector
from tripl.core.analyzers.anomaly_detector import (
    AnomalyDetectionSettings,
    DetectedAnomaly,
    DetectionResult,
    PhaseShift,
    SeriesPoint,
    _detect_trend_shift,
    _fit_components,
    _phase_anomaly_at,
    _phase_level_window,
    _select_phase_period,
    detect_anomalies,
    expand_series,
    forecast_next_buckets,
    required_history_buckets,
    settling_buckets_for,
)


def _bucket(hour: int) -> datetime:
    return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=hour)


def _daily_pattern_count(hour: int) -> int:
    hour_of_day = hour % 24
    if 9 <= hour_of_day < 12:
        return 60
    if 18 <= hour_of_day < 20:
        return 35
    return 12


SETTINGS = AnomalyDetectionSettings(
    baseline_window_buckets=14,
    min_history_buckets=7,
    sigma_threshold=3.0,
    min_expected_count=10,
)


def test_detect_anomalies_returns_empty_for_stable_series() -> None:
    points = [SeriesPoint(bucket=_bucket(hour), count=10) for hour in range(10)]

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(7),
        evaluation_end=_bucket(10),
        settings=SETTINGS,
    ).anomalies

    assert anomalies == []


def test_detect_anomalies_detects_spike_and_drop() -> None:
    spike_points = [SeriesPoint(bucket=_bucket(hour), count=10) for hour in range(10)]
    spike_points.append(SeriesPoint(bucket=_bucket(10), count=40))
    spike_anomalies = detect_anomalies(
        spike_points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(10),
        evaluation_end=_bucket(11),
        settings=SETTINGS,
    ).anomalies

    drop_points = [SeriesPoint(bucket=_bucket(hour), count=10) for hour in range(10)]
    drop_points.append(SeriesPoint(bucket=_bucket(10), count=0))
    drop_anomalies = detect_anomalies(
        drop_points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(10),
        evaluation_end=_bucket(11),
        settings=SETTINGS,
    ).anomalies

    assert [anomaly.direction for anomaly in spike_anomalies] == ["spike"]
    assert [anomaly.direction for anomaly in drop_anomalies] == ["drop"]
    assert spike_anomalies[0].bucket == _bucket(10)
    assert drop_anomalies[0].bucket == _bucket(10)


def test_detect_anomalies_uses_effective_stddev_for_flat_baseline() -> None:
    """A real spike on a flat count baseline is scored against the Poisson-aware
    effective_stddev (sqrt(expected)), not the raw stddev of 0. The floored
    denominator is surfaced on the anomaly (contract C1)."""
    points = [SeriesPoint(bucket=_bucket(hour), count=10) for hour in range(8)]
    points.append(SeriesPoint(bucket=_bucket(8), count=30))

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(8),
        evaluation_end=_bucket(9),
        settings=SETTINGS,
    ).anomalies

    assert len(anomalies) == 1
    assert anomalies[0].stddev == 0  # raw scale of a perfectly flat baseline
    # Poisson floor: sqrt(10) dominates the 1.0 absolute and 0.3 relative floors.
    assert isclose(anomalies[0].effective_stddev, sqrt(10), rel_tol=1e-9)
    assert isclose(anomalies[0].z_score, 20 / sqrt(10), rel_tol=1e-9)
    assert anomalies[0].kind == "rolling"
    assert anomalies[0].direction == "spike"


def test_detect_anomalies_poisson_floor_ignores_low_volume_noise() -> None:
    """a flat 10 +/- 0 count baseline must NOT flag a 10 -> 14
    move. sqrt(10) ~= 3.16, so a 3-sigma bar needs ~9-10 of deviation; +4 is
    Poisson noise, not an anomaly. The old fixed 1.0 floor scored it z=4."""
    points = [SeriesPoint(bucket=_bucket(hour), count=10) for hour in range(10)]
    points.append(SeriesPoint(bucket=_bucket(10), count=14))

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(10),
        evaluation_end=_bucket(11),
        settings=SETTINGS,
    ).anomalies

    assert anomalies == []


def test_detect_anomalies_detects_fractional_spike_without_zero_fill() -> None:
    """A sub-unit ratio movement (0.5 -> 0.9) must be detectable: fractional
    series swap the 1.0 absolute stddev floor for a magnitude-derived one and
    keep their float values instead of rounding toward 0."""
    fractional_settings = AnomalyDetectionSettings(
        baseline_window_buckets=14,
        min_history_buckets=7,
        sigma_threshold=3.0,
        min_expected_count=0,  # the fractional path always zeroes this gate
    )
    points = [SeriesPoint(bucket=_bucket(hour), count=0.5) for hour in range(10)]
    points.append(SeriesPoint(bucket=_bucket(10), count=0.9))

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(10),
        evaluation_end=_bucket(11),
        settings=fractional_settings,
        fill_gaps=False,
    ).anomalies

    assert [anomaly.direction for anomaly in anomalies] == ["spike"]
    assert anomalies[0].actual_count == 0.9
    assert anomalies[0].expected_count == 0.5


def test_detect_anomalies_fractional_noise_stays_quiet() -> None:
    """Micro-wobble below the magnitude-derived floor must not fire."""
    fractional_settings = AnomalyDetectionSettings(
        baseline_window_buckets=14,
        min_history_buckets=7,
        sigma_threshold=3.0,
        min_expected_count=0,
    )
    points = [SeriesPoint(bucket=_bucket(hour), count=0.5) for hour in range(10)]
    points.append(SeriesPoint(bucket=_bucket(10), count=0.508))

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(10),
        evaluation_end=_bucket(11),
        settings=fractional_settings,
        fill_gaps=False,
    ).anomalies

    assert anomalies == []


def test_detect_anomalies_respects_min_history_gate() -> None:
    points = [SeriesPoint(bucket=_bucket(hour), count=10) for hour in range(6)]
    points.append(SeriesPoint(bucket=_bucket(6), count=40))

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(6),
        evaluation_end=_bucket(7),
        settings=SETTINGS,
    ).anomalies

    assert anomalies == []


def test_detect_anomalies_respects_min_expected_count_gate() -> None:
    low_settings = AnomalyDetectionSettings(
        baseline_window_buckets=14,
        min_history_buckets=7,
        sigma_threshold=3.0,
        min_expected_count=20,
    )
    points = [SeriesPoint(bucket=_bucket(hour), count=10) for hour in range(8)]
    points.append(SeriesPoint(bucket=_bucket(8), count=0))

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(8),
        evaluation_end=_bucket(9),
        settings=low_settings,
    ).anomalies

    assert anomalies == []


def test_sub_threshold_series_early_exits_without_stl_fit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """a count series whose every bucket sits below
    ``min_expected_count`` can never emit (all paths are gated on it), so the
    detector must return [] BEFORE paying for the robust STL/MSTL fit — on real
    projects with hundreds of low-volume events that fit was ~1s per scope per
    scan. The series is long enough to have a phase period, so without the
    early exit ``_fit_components`` WOULD be called."""

    def _explode(*args: object, **kwargs: object) -> None:
        raise AssertionError("_fit_components must not run for a provably-silent series")

    monkeypatch.setattr(anomaly_detector, "_fit_components", _explode)

    high_settings = AnomalyDetectionSettings(
        baseline_window_buckets=14,
        min_history_buckets=7,
        sigma_threshold=3.0,
        min_expected_count=50,
    )
    # 400 hourly buckets of 1-8 events with a relative "spike" inside the
    # evaluation window — max(counts)=8, well under the 2x-headroom skip bound
    # (2*8=16 < 50).
    points = [SeriesPoint(bucket=_bucket(hour), count=1 + hour % 5) for hour in range(399)]
    points.append(SeriesPoint(bucket=_bucket(399), count=8))

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(399),
        evaluation_end=_bucket(400),
        settings=high_settings,
    ).anomalies

    assert anomalies == []


def test_max_count_at_threshold_is_not_early_exited() -> None:
    """A series whose max equals the threshold is far inside the 2x-headroom
    skip bound (2*10=20 >= 10), so full detection runs and the boundary
    drop-to-zero still flags."""
    points = [SeriesPoint(bucket=_bucket(hour), count=10) for hour in range(10)]
    points.append(SeriesPoint(bucket=_bucket(10), count=0))

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(10),
        evaluation_end=_bucket(11),
        settings=SETTINGS,  # min_expected_count=10 == max(counts)
    ).anomalies

    assert [anomaly.direction for anomaly in anomalies] == ["drop"]


def test_headroom_preserves_trend_shift_above_max_counts() -> None:
    """Adversarial-review counterexample: the deseasonalized STL
    trend is NOT bounded by max(counts). 10 days of day/night seasonality (45
    by day, 1 by night) followed by 2 days pinned flat at 45 — the troughs
    vanish, a genuine sustained level shift. The deseasonalized trend rises to
    ~54 while no observed count exceeds 45, so with min_expected_count=50 a
    naive max(counts)-based skip would silence a real trend signal. The 2x
    headroom keeps this series on the full path (2*45=90 >= 50).

    The observable is the trend detector RECOGNIZING the shift, not a persisted
    row: every per-bucket expectation on this series is under 45, and since
    the volume-gate fix the trend path applies the project's volume gate to the value
    it reports — exactly as the phase and rolling paths always have. What
    the gate must never do is skip the series before the detector sees it."""
    points = []
    for hour in range(12 * 24):
        is_flat_tail = hour >= 10 * 24
        is_daytime = hour % 24 < 12
        count = 45 if (is_flat_tail or is_daytime) else 1
        points.append(SeriesPoint(bucket=_bucket(hour), count=count))

    high_settings = AnomalyDetectionSettings(
        baseline_window_buckets=14,
        min_history_buckets=7,
        sigma_threshold=3.0,
        min_expected_count=50,
    )
    assert not anomaly_detector.is_provably_silent(45, high_settings.min_expected_count)

    expanded = expand_series(points, interval=timedelta(hours=1), end_exclusive=_bucket(12 * 24))
    components = _fit_components([point.count for point in expanded], interval=timedelta(hours=1))
    assert components is not None
    result = _detect_trend_shift(
        expanded,
        components,
        evaluation_start=_bucket(10 * 24),
        settings=high_settings,
        interval=timedelta(hours=1),
    )

    assert result.shifted_buckets  # the deseasonalized trend shift is still seen


def test_detect_anomalies_zero_fills_gaps_after_first_seen_bucket() -> None:
    points = [SeriesPoint(bucket=_bucket(hour), count=10) for hour in range(8)]

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(8),
        evaluation_end=_bucket(9),
        settings=SETTINGS,
    ).anomalies

    assert len(anomalies) == 1
    assert anomalies[0].bucket == _bucket(8)
    assert anomalies[0].actual_count == 0
    assert anomalies[0].direction == "drop"


def test_detect_anomalies_respects_repeating_daily_pattern_with_stl() -> None:
    points = [
        SeriesPoint(bucket=_bucket(hour), count=_daily_pattern_count(hour))
        for hour in range(24 * 10)
    ]

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(24 * 10 - 1),
        evaluation_end=_bucket(24 * 10),
        settings=SETTINGS,
    ).anomalies

    assert anomalies == []


def test_detect_anomalies_detects_spike_on_top_of_repeating_daily_pattern() -> None:
    points = [
        SeriesPoint(bucket=_bucket(hour), count=_daily_pattern_count(hour))
        for hour in range(24 * 10)
    ]
    anomaly_hour = 24 * 10 - 15  # 09:00 in the last day
    points[anomaly_hour] = SeriesPoint(bucket=_bucket(anomaly_hour), count=160)

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(anomaly_hour),
        evaluation_end=_bucket(24 * 10),
        settings=SETTINGS,
    ).anomalies

    spike_anomaly = next(
        anomaly for anomaly in anomalies if anomaly.bucket == _bucket(anomaly_hour)
    )
    assert spike_anomaly.direction == "spike"
    assert spike_anomaly.expected_count > 30


def test_detect_anomalies_skips_micro_deviation_on_high_volume_flat_baseline() -> None:
    """Bug fix: a 1% wobble on a 1000-count baseline should not be a 10-sigma
    anomaly. The relative stddev floor (3% of expected) clamps the z-score so
    only meaningful relative changes trip the threshold.
    """
    points = [SeriesPoint(bucket=_bucket(hour), count=1000) for hour in range(10)]
    points.append(SeriesPoint(bucket=_bucket(10), count=1010))

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(10),
        evaluation_end=_bucket(11),
        settings=SETTINGS,
    ).anomalies

    assert anomalies == []


def test_detect_anomalies_still_flags_meaningful_high_volume_change() -> None:
    """Sanity check that the relative floor doesn't suppress real spikes on
    high-volume series — a 30% jump on a 1000-baseline still trips."""
    points = [SeriesPoint(bucket=_bucket(hour), count=1000) for hour in range(10)]
    points.append(SeriesPoint(bucket=_bucket(10), count=1300))

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(10),
        evaluation_end=_bucket(11),
        settings=SETTINGS,
    ).anomalies

    assert len(anomalies) == 1
    assert anomalies[0].direction == "spike"


def test_detect_anomalies_detects_sustained_growth_on_top_of_daily_pattern() -> None:
    points = [
        SeriesPoint(bucket=_bucket(hour), count=_daily_pattern_count(hour))
        for hour in range(24 * 10)
    ]
    growth_hours = [24 * 10 - 15, 24 * 10 - 14, 24 * 10 - 13]  # 09:00, 10:00, 11:00
    for hour in growth_hours:
        points[hour] = SeriesPoint(bucket=_bucket(hour), count=_daily_pattern_count(hour) + 35)

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(24 * 10 - 24),
        evaluation_end=_bucket(24 * 10),
        settings=SETTINGS,
    ).anomalies

    anomaly_buckets = {anomaly.bucket for anomaly in anomalies}
    assert _bucket(growth_hours[-1]) in anomaly_buckets
    sustained_anomaly = next(
        anomaly for anomaly in anomalies if anomaly.bucket == _bucket(growth_hours[-1])
    )
    assert sustained_anomaly.direction == "spike"
    assert sustained_anomaly.actual_count == _daily_pattern_count(growth_hours[-1]) + 35


def test_forecast_next_buckets_returns_empty_without_enough_history() -> None:
    points = [SeriesPoint(bucket=_bucket(hour), count=10) for hour in range(5)]

    assert forecast_next_buckets(points, interval=timedelta(hours=1), horizon=1) == []


def test_forecast_next_buckets_predicts_seasonal_pattern() -> None:
    # Two full weeks of an hourly daily-shape series; the next bucket should
    # follow the same hour-of-day pattern.
    hours = 24 * 14
    points = [
        SeriesPoint(bucket=_bucket(hour), count=_daily_pattern_count(hour)) for hour in range(hours)
    ]

    forecast = forecast_next_buckets(points, interval=timedelta(hours=1), horizon=3)

    assert len(forecast) == 3
    next_hours = [hours, hours + 1, hours + 2]
    for prediction, hour in zip(forecast, next_hours, strict=True):
        assert prediction.bucket == _bucket(hour)
        # Within 25% of the historical value at the matching hour-of-day —
        # STL trend wobble can pull the absolute value a bit either way.
        target = _daily_pattern_count(hour)
        assert abs(prediction.expected_count - target) <= max(target * 0.25, 5)
        assert prediction.stddev >= 0


def test_forecast_next_buckets_handles_zero_horizon() -> None:
    points = [SeriesPoint(bucket=_bucket(hour), count=10) for hour in range(50)]
    assert forecast_next_buckets(points, interval=timedelta(hours=1), horizon=0) == []


def _weekly_pattern_count(hour: int) -> int:
    """Deterministic hourly series with a daily shape and a weekend dip — the
    kind of strongly seasonal volume that made the old detector fire every
    cycle at the same phase."""
    hour_of_day = hour % 24
    day_of_week = (hour // 24) % 7
    if 9 <= hour_of_day < 12:
        level = 600
    elif 12 <= hour_of_day < 18:
        level = 450
    elif 18 <= hour_of_day < 22:
        level = 300
    else:
        level = 120  # overnight trough
    if day_of_week in (5, 6):
        level = int(level * 0.6)  # weekend
    return level


def _four_weeks() -> list[SeriesPoint]:
    return [
        SeriesPoint(bucket=_bucket(hour), count=_weekly_pattern_count(hour))
        for hour in range(24 * 28)
    ]


def test_required_history_buckets_covers_longest_seasonal_cycle() -> None:
    # Hourly: 3 weeks (hour-of-week * 3) dominates the 14-bucket rolling window.
    assert required_history_buckets(timedelta(hours=1), SETTINGS) == 24 * 7 * 3
    assert required_history_buckets(timedelta(hours=6), SETTINGS) == 4 * 7 * 3
    assert required_history_buckets(timedelta(days=1), SETTINGS) == 7 * 3


def test_phase_baseline_no_false_positive_on_recurring_seasonal_trough() -> None:
    """Regression: a strongly seasonal series with recurring daily troughs and a
    weekend dip must not flag the trough as a drop every cycle. The whole last
    day is evaluated; a clean series must yield zero anomalies."""
    points = _four_weeks()

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(24 * 28 - 24),
        evaluation_end=_bucket(24 * 28),
        settings=SETTINGS,
    ).anomalies

    assert anomalies == []


def test_phase_baseline_catches_real_drop_at_trough() -> None:
    points = _four_weeks()
    trough_hour = 24 * 28 - 20  # 04:00 on the last day, normally the daily low
    points[trough_hour] = SeriesPoint(
        bucket=_bucket(trough_hour), count=_weekly_pattern_count(trough_hour) // 4
    )

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(trough_hour),
        evaluation_end=_bucket(24 * 28),
        settings=SETTINGS,
    ).anomalies

    drop = next(anomaly for anomaly in anomalies if anomaly.bucket == _bucket(trough_hour))
    assert drop.direction == "drop"


def test_phase_baseline_catches_spike_at_peak() -> None:
    points = _four_weeks()
    peak_hour = 24 * 28 - 14  # 10:00 on the last day, normally the daily peak
    points[peak_hour] = SeriesPoint(
        bucket=_bucket(peak_hour), count=_weekly_pattern_count(peak_hour) * 3
    )

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(peak_hour),
        evaluation_end=_bucket(24 * 28),
        settings=SETTINGS,
    ).anomalies

    spike = next(anomaly for anomaly in anomalies if anomaly.bucket == _bucket(peak_hour))
    assert spike.direction == "spike"


def test_hybrid_detects_sustained_level_shift_on_seasonal_series() -> None:
    """A sustained +35% step on top of the seasonal pattern should surface as the
    shift begins, via either the per-bucket phase baseline or the deseasonalized
    trend-shift detector. It is evaluated across the shift region (not just the
    final bucket): once the phase baseline re-levels to the new level
    the tail buckets stop flagging, which is the point — a level shift is ONE
    incident, not one flag per bucket."""
    points = [
        SeriesPoint(bucket=_bucket(hour), count=_weekly_pattern_count(hour))
        for hour in range(24 * 28)
    ]
    shift_start = 24 * 23  # last 5 days run 35% hot
    for hour in range(shift_start, 24 * 28):
        points[hour] = SeriesPoint(
            bucket=_bucket(hour), count=int(_weekly_pattern_count(hour) * 1.35)
        )

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(shift_start),
        evaluation_end=_bucket(24 * 28),
        settings=SETTINGS,
    ).anomalies

    assert any(anomaly.direction == "spike" for anomaly in anomalies)


def test_phase_baseline_relevels_sustained_shift_instead_of_flagging_every_bucket() -> None:
    """a level that stepped up ~6x two cycles ago and has been stable
    since must NOT flag every bucket. On a real production instance such an event showed 166
    of 167 hourly buckets flagged because the same-phase median stayed anchored to
    the pre-shift level. Re-leveling the phase expectation to the current level
    fixes it: a whole day of the stable-high plateau yields no per-bucket flags."""
    points = []
    for hour in range(24 * 28):
        base = _weekly_pattern_count(hour)
        # Weeks 3 and 4 (the last 14 days) run at ~6x the earlier level, stably.
        multiplier = 6 if hour >= 24 * 14 else 1
        points.append(SeriesPoint(bucket=_bucket(hour), count=base * multiplier))

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(24 * 28 - 24),  # the whole last day
        evaluation_end=_bucket(24 * 28),
        settings=SETTINGS,
    ).anomalies

    assert anomalies == []


def test_phase_baseline_poisson_floor_ignores_low_count_wobble() -> None:
    """on a low-count seasonal series the phase path must not flag a
    Poisson wobble. Baseline ~11/bucket; a +3 move (11 -> 14) is ~0.9 sigma under
    sqrt(11) spread, not an anomaly. Before the phase Poisson floor this scored
    z=3 against the 1.0 absolute floor and flagged every hour."""
    points = [SeriesPoint(bucket=_bucket(hour), count=11) for hour in range(24 * 28)]
    last = 24 * 28 - 1
    points[last] = SeriesPoint(bucket=_bucket(last), count=14)

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(last),
        evaluation_end=_bucket(24 * 28),
        settings=SETTINGS,
    ).anomalies

    assert anomalies == []


def test_covered_buckets_gap_is_not_flagged_as_drop() -> None:
    """Contract C2: a collection gap (a bucket the scan never
    observed) must be EXCLUDED from evaluation, not zero-filled into a fake
    'drop'. Without covered_buckets the same missing bucket zero-fills and flags
    (see test_detect_anomalies_zero_fills_gaps_after_first_seen_bucket)."""
    points = [SeriesPoint(bucket=_bucket(hour), count=10) for hour in range(8)]
    covered = {_bucket(hour) for hour in range(8)}  # bucket 8 was never scanned

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(8),
        evaluation_end=_bucket(9),
        settings=SETTINGS,
        covered_buckets=covered,
    ).anomalies

    assert anomalies == []


def test_covered_buckets_none_is_byte_identical_zero_fill() -> None:
    """Sanity: passing covered_buckets=None leaves the historical zero-fill drop
    behavior unchanged, so the collection-gap fix is strictly opt-in."""
    points = [SeriesPoint(bucket=_bucket(hour), count=10) for hour in range(8)]

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(8),
        evaluation_end=_bucket(9),
        settings=SETTINGS,
        covered_buckets=None,
    ).anomalies

    assert len(anomalies) == 1
    assert anomalies[0].direction == "drop"
    assert anomalies[0].actual_count == 0


def test_covered_buckets_still_flags_real_change_in_covered_bucket() -> None:
    """A bucket that WAS covered still evaluates normally: a real spike inside
    the covered set is flagged even when the fix is active."""
    points = [SeriesPoint(bucket=_bucket(hour), count=10) for hour in range(10)]
    points.append(SeriesPoint(bucket=_bucket(10), count=40))
    covered = {_bucket(hour) for hour in range(11)}  # every bucket scanned

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(10),
        evaluation_end=_bucket(11),
        settings=SETTINGS,
        covered_buckets=covered,
    ).anomalies

    assert [anomaly.direction for anomaly in anomalies] == ["spike"]


def test_expand_series_excludes_uncovered_buckets() -> None:
    """expand_series drops uncovered buckets entirely and zero-fills covered
    ones with no data point (a genuine 'scan ran, zero events')."""
    points = [SeriesPoint(bucket=_bucket(0), count=5), SeriesPoint(bucket=_bucket(2), count=7)]
    covered = {_bucket(0), _bucket(1), _bucket(2)}  # bucket 3 uncovered

    expanded = expand_series(
        points,
        interval=timedelta(hours=1),
        end_exclusive=_bucket(4),
        covered_buckets=covered,
    )

    assert [point.bucket for point in expanded] == [_bucket(0), _bucket(1), _bucket(2)]
    assert [point.count for point in expanded] == [5, 0, 7]  # bucket 1 zero-filled


def test_effective_stddev_and_kind_populated_on_every_path() -> None:
    """Contract C1: effective_stddev is the positive floored denominator and
    kind is one of the four labels, on both the rolling and phase paths."""
    allowed_kinds = {"phase", "rolling", "trend", "fractional"}

    rolling_points = [SeriesPoint(bucket=_bucket(hour), count=10) for hour in range(10)]
    rolling_points.append(SeriesPoint(bucket=_bucket(10), count=40))
    rolling = detect_anomalies(
        rolling_points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(10),
        evaluation_end=_bucket(11),
        settings=SETTINGS,
    ).anomalies
    assert rolling[0].kind == "rolling"
    assert rolling[0].effective_stddev > 0
    # z-score is recomputable from the surfaced effective_stddev.
    expected_z = (rolling[0].actual_count - rolling[0].expected_count) / rolling[0].effective_stddev
    assert isclose(rolling[0].z_score, expected_z, rel_tol=1e-9)

    phase_points = _four_weeks()
    peak_hour = 24 * 28 - 14
    phase_points[peak_hour] = SeriesPoint(
        bucket=_bucket(peak_hour), count=_weekly_pattern_count(peak_hour) * 3
    )
    phase = detect_anomalies(
        phase_points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(peak_hour),
        evaluation_end=_bucket(24 * 28),
        settings=SETTINGS,
    ).anomalies
    spike = next(anomaly for anomaly in phase if anomaly.bucket == _bucket(peak_hour))
    assert spike.kind in allowed_kinds
    assert spike.effective_stddev > 0


def _smooth_sinusoid_count(hour: int) -> float:
    """A visually-flat daily sinusoid: level ~1000 with a +/-3% swing. The kind
    of series the old trend-shift detector over-flagged — the
    trend never actually drifts, only the seasonal component wobbles."""
    return 1000.0 + 30.0 * sin(2 * pi * (hour % 24) / 24)


def test_trend_shift_ignores_smooth_few_percent_daily_sinusoid() -> None:
    """A smooth few-percent daily sinusoid must raise ~zero trend anomalies: the
    deseasonalized trend is flat, so no bucket clears the relative effect-size
    gate. This is the primary over-flagging case from complaint 2."""
    hours = 24 * 28
    points = [
        SeriesPoint(bucket=_bucket(hour), count=_smooth_sinusoid_count(hour))
        for hour in range(hours)
    ]

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(hours - 24),  # evaluate the whole last day
        evaluation_end=_bucket(hours),
        settings=SETTINGS,
    ).anomalies

    assert anomalies == []


def test_trend_shift_collapses_sustained_shift_to_single_anomaly() -> None:
    """A genuine sustained 30% level shift must surface as exactly ONE trend
    anomaly, not one row per shifted bucket. Exercises the trend-shift detector
    in isolation so the per-bucket phase baseline can't add extra rows."""
    days = 28
    hours = 24 * days
    shift_start = 24 * 23  # last 5 days run 30% hot
    counts = [
        _daily_pattern_count(hour) * (1.30 if hour >= shift_start else 1.0) for hour in range(hours)
    ]
    points = [SeriesPoint(bucket=_bucket(hour), count=counts[hour]) for hour in range(hours)]
    expanded = expand_series(points, interval=timedelta(hours=1), end_exclusive=_bucket(hours))
    components = _fit_components([point.count for point in expanded], interval=timedelta(hours=1))
    assert components is not None

    trend_anomalies = _detect_trend_shift(
        expanded,
        components,
        evaluation_start=_bucket(shift_start),  # window spans the whole shift run
        settings=SETTINGS,
        interval=timedelta(hours=1),
    ).anomalies

    assert len(trend_anomalies) == 1
    assert trend_anomalies[0].direction == "spike"


def test_trend_shift_still_flags_sharp_spike_via_phase_detector() -> None:
    """The trend-path changes must not weaken the sharp-spike path: a single
    isolated spike is still caught (by the phase/rolling detector)."""
    points = [
        SeriesPoint(bucket=_bucket(hour), count=_weekly_pattern_count(hour))
        for hour in range(24 * 28)
    ]
    peak_hour = 24 * 28 - 14  # 10:00 on the last day, normally the daily peak
    points[peak_hour] = SeriesPoint(
        bucket=_bucket(peak_hour), count=_weekly_pattern_count(peak_hour) * 4
    )

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(peak_hour),
        evaluation_end=_bucket(24 * 28),
        settings=SETTINGS,
    ).anomalies

    spike = next(anomaly for anomaly in anomalies if anomaly.bucket == _bucket(peak_hour))
    assert spike.direction == "spike"


def test_trend_shift_direction_matches_actual_vs_expected() -> None:
    """a trend-shift row's stored direction is derived from the
    ACTUAL point vs its reconstructed expected level, so it can never contradict
    the point. A sustained DOWNWARD shift reads 'drop' and every emitted row
    satisfies direction == 'spike' iff actual >= expected."""
    days = 28
    hours = 24 * days
    # A full week cold: shorter shifts are attenuated by the week-over-week STL
    # trend comparison + the anti-over-flagging gates (0.05 floor, 15% min shift) —
    # intended; this test only needs one real trend row to check direction.
    shift_start = 24 * 21  # last 7 days run 30% cold
    counts = [
        _daily_pattern_count(hour) * (0.70 if hour >= shift_start else 1.0) for hour in range(hours)
    ]
    points = [SeriesPoint(bucket=_bucket(hour), count=counts[hour]) for hour in range(hours)]
    expanded = expand_series(points, interval=timedelta(hours=1), end_exclusive=_bucket(hours))
    components = _fit_components([point.count for point in expanded], interval=timedelta(hours=1))
    assert components is not None

    trend_anomalies = _detect_trend_shift(
        expanded,
        components,
        evaluation_start=_bucket(shift_start),
        settings=SETTINGS,
        interval=timedelta(hours=1),
    ).anomalies

    assert len(trend_anomalies) >= 1
    for anomaly in trend_anomalies:
        assert anomaly.kind == "trend"
        assert anomaly.effective_stddev > 0
        expected_direction = "spike" if anomaly.actual_count >= anomaly.expected_count else "drop"
        assert anomaly.direction == expected_direction
    assert trend_anomalies[0].direction == "drop"


# A zero floor is what makes the trend path's clamped-to-zero expectation
# reachable at all: for any positive floor the volume gate on the REPORTED value
# already rejects it. This is the acme-ios configuration the 14
# production rows came from.
ZERO_FLOOR_SETTINGS = AnomalyDetectionSettings(
    baseline_window_buckets=14,
    min_history_buckets=7,
    sigma_threshold=4.0,
    min_expected_count=0,
)


def test_trend_shift_emits_only_when_something_moved() -> None:
    """a bucket with neither an expectation nor any traffic is not
    a spike, it is no movement, and no row may be written for it. Only the PAIR
    is degenerate — the three other corners of the same boundary still emit.

    Hand-built components so every corner is exact and costs no MSTL fit.
    The reconstructed expectation at the anchor is ``trend[anchor - 168] +
    seasonal[anchor]`` = ``-6.0 + seasonal``, which the clamp at the emit site
    turns into exactly 0.0 for the low-seasonal cases; the negative pre-shift
    level is what a real STL fit produces inside a run of dead buckets."""
    hours = 24 * 22  # 3 full hour-of-week cycles, so period 168 is selectable
    anchor = hours - 1

    def trend_rows(seasonal_at_anchor: float, anchor_count: float) -> list[DetectedAnomaly]:
        points = [SeriesPoint(bucket=_bucket(hour), count=1.0) for hour in range(hours)]
        points[anchor] = SeriesPoint(bucket=_bucket(anchor), count=anchor_count)
        trend = [1.0] * hours
        trend[anchor] = 0.5
        trend[anchor - 168] = -6.0
        seasonal = [0.0] * hours
        seasonal[anchor] = seasonal_at_anchor
        return _detect_trend_shift(
            points,
            (tuple(trend), tuple(seasonal), tuple([0.0] * hours)),
            evaluation_start=_bucket(anchor - 1),
            settings=ZERO_FLOOR_SETTINGS,
            interval=timedelta(hours=1),
        ).anomalies

    # Nothing expected and nothing arrived: the pre-fix code read ``0 >= 0`` as a
    # spike and wrote "0 actual vs 0 expected".
    assert trend_rows(0.5, 0.0) == []

    # ...but traffic against a zero expectation is a real spike from nothing and
    # must survive. This assertion is what keeps the fix honest.
    spike_from_nothing = trend_rows(0.5, 40.0)
    assert [
        (row.direction, row.actual_count, row.expected_count) for row in spike_from_nothing
    ] == [("spike", 40.0, 0.0)]

    # A NEGATIVE actual against the same clamped-zero expectation is a real drop.
    # The ``point.count == 0.0`` half stays as hypothetical as it always was: it
    # can only bite alongside ``expected_count == 0.0``, and the only lanes that
    # let a zero expectation past the volume gate (count-shaped scopes, the
    # platform-parity ratio) are non-negative by construction, so ``signed`` is
    # False there and an actual below zero cannot arise. What the signed-series change made
    # live is the EXPECTED half — ``== 0.0`` rather than ``<= 0.0`` — because a
    # signed series' reconstruction is no longer clamped up to zero. This harness
    # calls ``_detect_trend_shift`` directly, which defaults to ``signed=False``,
    # so what it pins is the COUNT path; the signed lane is pinned in
    # ``test_metric_scope_purge.py`` by
    # ``test_trend_shift_reports_a_signed_expectation`` (the expectation VALUE)
    # and ``test_trend_shift_emits_an_empty_bucket_against_a_negative_expectation``
    # (the guard spelling itself).
    assert [(row.direction, row.expected_count) for row in trend_rows(0.5, -3.0)] == [("drop", 0.0)]

    # Both halves of the boundary against a REAL expectation are untouched.
    assert [(row.direction, row.expected_count) for row in trend_rows(10.0, 0.0)] == [("drop", 4.0)]
    assert [(row.direction, row.expected_count) for row in trend_rows(10.0, 40.0)] == [
        ("spike", 4.0)
    ]


def test_trend_shift_does_not_write_a_zero_expectation_against_an_empty_bucket() -> None:
    """The same shape through the real MSTL fit, which is how production got its
    14 rows. A scope busy 09:00-18:00 with genuinely empty nights,
    dead for 8 days, then alive again: inside the dead run the deseasonalized
    trend overshoots NEGATIVE, so one seasonal period later the per-bucket
    reconstruction clamps to exactly 0.0 — and the bucket it anchors on is a
    night bucket that is legitimately empty. Pre-fix that wrote one row reading
    "spike, 0.0 actual vs 0.0 expected" at z=+4.03.

    Asserts the property and not the bucket: the anchor moved between hours
    across neighbouring fixture shapes, so it is a function of the fit."""
    hours = 24 * 37
    points = []
    for hour in range(hours):
        is_alive = hour // 24 < 21 or hour // 24 >= 29  # 21 days alive, 8 dead, 8 alive again
        is_open = 9 <= hour % 24 < 18
        count = 40.0 if is_alive and is_open else 0.0
        points.append(SeriesPoint(bucket=_bucket(hour), count=count))

    def is_zero_versus_zero(row: DetectedAnomaly) -> bool:
        return row.expected_count == 0.0 and row.actual_count == 0.0

    evaluation_start = _bucket(hours - (24 * 8 + 12))  # covers the whole return to life
    expanded = expand_series(points, interval=timedelta(hours=1), end_exclusive=_bucket(hours))
    components = _fit_components([point.count for point in expanded], interval=timedelta(hours=1))
    assert components is not None

    trend_result = _detect_trend_shift(
        expanded,
        components,
        evaluation_start=evaluation_start,
        settings=ZERO_FLOOR_SETTINGS,
        interval=timedelta(hours=1),
    )

    # The fixture must still reach the emit site, or a future refit that stops
    # producing a shifted run would let this test pass while proving nothing.
    assert trend_result.shifted_buckets
    assert [row for row in trend_result.anomalies if is_zero_versus_zero(row)] == []

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=evaluation_start,
        evaluation_end=_bucket(hours),
        settings=ZERO_FLOOR_SETTINGS,
    ).anomalies

    assert [row for row in anomalies if is_zero_versus_zero(row)] == []
    # ...and the incident itself is still announced: the per-bucket phase path
    # reports the return to life, so suppressing the degenerate row loses nothing.
    assert [row for row in anomalies if row.kind == "phase" and row.actual_count > 0]


# --------------------------------------------------------------------------
# Ingestion settling
# --------------------------------------------------------------------------


def test_settling_buckets_for_converts_wall_clock_allowance_per_grid() -> None:
    """The allowance is wall-clock; each grid rounds it UP to whole buckets, so
    any positive allowance withholds at least one bucket."""
    allowance = timedelta(hours=2)

    assert settling_buckets_for(timedelta(minutes=15), allowance) == 8
    assert settling_buckets_for(timedelta(hours=1), allowance) == 2
    assert settling_buckets_for(timedelta(hours=6), allowance) == 1
    assert settling_buckets_for(timedelta(days=1), allowance) == 1
    assert settling_buckets_for(timedelta(hours=1), timedelta(0)) == 0


def _still_filling_peak_series() -> tuple[list[SeriesPoint], int]:
    """28 days of the daily pattern whose LAST bucket is a peak hour that the
    warehouse has only partly delivered (20 of the usual 60)."""
    hours = 24 * 28 - 12  # last index lands on hour-of-day 11, a pattern peak
    counts = [float(_daily_pattern_count(hour)) for hour in range(hours)]
    counts[-1] = 20.0
    return [SeriesPoint(bucket=_bucket(hour), count=counts[hour]) for hour in range(hours)], hours


def test_settling_allowance_suppresses_drop_on_still_filling_newest_bucket() -> None:
    """the newest bucket is scored while the warehouse is still
    delivering it, so a partly-filled 20-of-60 peak reads as a 5-sigma drop that
    evaporates once the rows land. One settling bucket holds the scoring back."""
    points, hours = _still_filling_peak_series()

    unsettled = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(hours - 1),
        evaluation_end=_bucket(hours),
        settings=SETTINGS,
        settling_buckets=0,
    ).anomalies
    settled = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(hours - 1),
        evaluation_end=_bucket(hours),
        settings=SETTINGS,
        settling_buckets=1,
    ).anomalies

    assert [anomaly.direction for anomaly in unsettled] == ["drop"]  # today's behavior
    assert settled == []  # the still-filling bucket is scored by a later scan


def test_settling_allowance_keeps_the_series_complete() -> None:
    """Only EMISSION is held back: a withheld newest bucket still feeds the
    baseline, so an older bucket inside the same window is scored exactly as it
    would be without the allowance."""
    points, hours = _still_filling_peak_series()
    # Break an older bucket too — it must surface either way.
    broken = hours - 5
    points[broken] = SeriesPoint(bucket=_bucket(broken), count=0.0)

    without = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(broken),
        evaluation_end=_bucket(hours),
        settings=SETTINGS,
        settling_buckets=0,
    ).anomalies
    with_allowance = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(broken),
        evaluation_end=_bucket(hours),
        settings=SETTINGS,
        settling_buckets=1,
    ).anomalies

    older = next(anomaly for anomaly in without if anomaly.bucket == _bucket(broken))
    still_older = next(anomaly for anomaly in with_allowance if anomaly.bucket == _bucket(broken))
    assert isclose(still_older.z_score, older.z_score, rel_tol=1e-9)
    assert all(anomaly.bucket != _bucket(hours - 1) for anomaly in with_allowance)


def _day(index: int) -> datetime:
    return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=index)


def test_settling_allowance_holds_back_newest_present_fractional_bucket() -> None:
    """a 1d ratio metric whose newest stored bucket reads 0 because
    the inputs that define it are not in yet. The bucket is two grid slots behind
    ``evaluation_end``, so the allowance must be measured from the end of the
    PRESENT series, not from the grid."""
    ratios = [0.11 + 0.004 * ((index * 7) % 5 - 2) for index in range(30)]
    ratios[-1] = 0.0  # inputs for the newest bucket have not landed
    points = [SeriesPoint(bucket=_day(index), count=ratios[index]) for index in range(30)]
    fractional_settings = AnomalyDetectionSettings(
        baseline_window_buckets=14,
        min_history_buckets=7,
        sigma_threshold=3.0,
        min_expected_count=1e-6,
    )

    kwargs = {
        "interval": timedelta(days=1),
        "evaluation_start": _day(28),
        "evaluation_end": _day(31),  # grid runs two slots past the newest point
        "settings": fractional_settings,
        "fill_gaps": False,
    }
    unsettled = detect_anomalies(points, settling_buckets=0, **kwargs).anomalies
    settled = detect_anomalies(points, settling_buckets=1, **kwargs).anomalies

    assert [anomaly.direction for anomaly in unsettled] == ["drop"]
    assert settled == []


# --------------------------------------------------------------------------
# One incident, one signal
# --------------------------------------------------------------------------


def _stepped_daily_counts(*, total_hours: int, step_hour: int, factor: float) -> list[float]:
    """A high-volume daily pattern that steps to ``factor`` once and stays there."""
    return [
        _daily_pattern_count(hour) * 10 * (factor if hour >= step_hour else 1.0)
        for hour in range(total_hours)
    ]


def _simulate_hourly_scans(
    counts: list[float],
    *,
    first_end_hour: int,
    last_end_hour: int,
    reeval_buckets: int = 30,
) -> tuple[dict[datetime, DetectedAnomaly], list[int]]:
    """Replay successive hourly scans with the production window arithmetic.

    Each scan evaluates ``[end - reeval_buckets, end)`` and persists with the
    production delete semantics (``_replace_scope_anomalies`` clears only that
    window before re-inserting). Returns the final stored rows and the row count
    observed after every scan.
    """
    persisted: dict[datetime, DetectedAnomaly] = {}
    sizes: list[int] = []
    for end_hour in range(first_end_hour, last_end_hour):
        evaluation_start = _bucket(end_hour - reeval_buckets)
        evaluation_end = _bucket(end_hour)
        found = detect_anomalies(
            [SeriesPoint(bucket=_bucket(hour), count=counts[hour]) for hour in range(end_hour)],
            interval=timedelta(hours=1),
            evaluation_start=evaluation_start,
            evaluation_end=evaluation_end,
            settings=SETTINGS,
        ).anomalies
        persisted = {
            bucket: anomaly
            for bucket, anomaly in persisted.items()
            if not evaluation_start <= bucket < evaluation_end
        }
        persisted.update({anomaly.bucket: anomaly for anomaly in found})
        sizes.append(len(persisted))
    return persisted, sizes


def test_sustained_level_change_is_one_row_not_one_per_scan() -> None:
    """the run-collapse invariant only ever held inside a single
    invocation. The evaluation window slides one bucket per hourly scan and the
    delete window slides with it, so a window-anchored trend row was written one
    bucket further along every run and never revisited — one incident accumulated
    one row per scan (90 scans over this series left 17 rows, 14 of them trend).
    Anchored at the run's true start the same incident stays a single row."""
    step_hour = 24 * 9
    total_hours = 24 * 13
    counts = _stepped_daily_counts(total_hours=total_hours, step_hour=step_hour, factor=0.5)

    persisted, sizes = _simulate_hourly_scans(
        counts, first_end_hour=step_hour + 6, last_end_hour=total_hours
    )

    assert len(persisted) == 1
    row = next(iter(persisted.values()))
    assert row.kind == "trend"
    assert row.direction == "drop"
    # Dated when the level moved, not when the last scan ran.
    assert _bucket(step_hour) <= row.bucket <= _bucket(step_hour + 24)
    # No scan ever accumulated a wall of rows, and the tail is perfectly flat:
    # an ongoing condition stops re-entering the list as new.
    assert max(sizes) <= 6
    assert sizes[-20:] == [sizes[-1]] * 20


def test_flat_addition_on_a_seasonal_series_stays_inside_its_trend_run() -> None:
    """A level change that ADDS a flat amount each hour (a bot, a new
    integration, a backfill) lifts a seasonal series' quiet hours by many times
    the ratio its trend moved. Scored only against the scaled shift, the night
    three days after a +80/h step (hours +72 to +78) read as new incidents and
    left the run, and the newest of them alerted. Scored against the added shift
    too, they stay folded into the run's one trend row. The first two days'
    rows are the per-bucket baseline catching up, with or without the run, so
    the test looks from hour +60 on."""
    rng = random.Random(3)
    total_hours = 24 * 28
    step_hour = total_hours - 24 * 5

    def rate(hour: int) -> float:
        hour_of_day, day = hour % 24, hour // 24
        daytime = max(0.0, sin((hour_of_day - 6) / 18 * pi)) if hour_of_day >= 6 else 0.0
        weekday = 0.7 if day % 7 >= 5 else 1.0
        return (40 + 160 * daytime) * weekday + (80 if hour >= step_hour else 0)

    counts = [
        float(max(0, round(rng.gauss(rate(hour), sqrt(rate(hour)))))) for hour in range(total_hours)
    ]

    # Back-to-back production windows over everything a day after the step.
    from_hour_60 = _bucket(step_hour + 60)
    late_rows: list[DetectedAnomaly] = []
    for end_hour in range(step_hour + 24 + 30, total_hours + 1, 30):
        late_rows += [
            anomaly
            for anomaly in detect_anomalies(
                [SeriesPoint(bucket=_bucket(hour), count=counts[hour]) for hour in range(end_hour)],
                interval=timedelta(hours=1),
                evaluation_start=_bucket(end_hour - 30),
                evaluation_end=_bucket(end_hour),
                settings=SETTINGS,
            ).anomalies
            if anomaly.direction == "spike" and anomaly.bucket >= from_hour_60
        ]

    assert late_rows == []


def _quiet_night_busy_day(hour: int) -> float:
    """40 an hour at night, rising to 200 by mid-afternoon, 30% lower at weekends."""
    hour_of_day, day = hour % 24, hour // 24
    daytime = max(0.0, sin((hour_of_day - 6) / 18 * pi)) if hour_of_day >= 6 else 0.0
    return (40 + 160 * daytime) * (0.7 if day % 7 >= 5 else 1.0)


def _newest_bucket_rows(
    rates: list[float], *, seed: int, settings: AnomalyDetectionSettings = SETTINGS
) -> list[DetectedAnomaly]:
    """Poisson-like counts drawn around ``rates``, scored the way a production
    scan scores them (the newest 30 buckets), and the rows on the newest one."""
    rng = random.Random(seed)
    counts = [float(max(0, round(rng.gauss(rate, sqrt(rate))))) for rate in rates]
    newest = len(counts) - 1
    return [
        anomaly
        for anomaly in detect_anomalies(
            [SeriesPoint(bucket=_bucket(hour), count=count) for hour, count in enumerate(counts)],
            interval=timedelta(hours=1),
            evaluation_start=_bucket(newest - 29),
            evaluation_end=_bucket(newest + 1),
            settings=settings,
        ).anomalies
        if anomaly.bucket == _bucket(newest)
    ]


def test_a_night_spike_days_after_a_doubling_keeps_its_row() -> None:
    """Three days after the series doubled, a x3 spike at 03:00 (157 against
    an expectation of 52.5) sat inside the doubling's trend run. The per-bucket
    expectation is re-levelled to the trailing day, so it already carried the
    doubling, and raised once more by the run's median move (+131 an hour,
    mostly busy hours) it read the spike as the doubling itself. The spike had
    no row, and it was the series' newest bucket."""
    newest = 24 * 26 + 3
    rates = [
        _quiet_night_busy_day(hour) * (2.0 if hour >= newest - 72 else 1.0)
        for hour in range(newest + 1)
    ]
    rates[newest] *= 3

    rows = _newest_bucket_rows(rates, seed=1)

    assert [(row.kind, row.direction) for row in rows] == [("phase", "spike")]


def test_a_spike_days_after_a_launch_keeps_its_row() -> None:
    """An event that went from a trickle to full volume four and a half days
    ago, with a x4 spike at 14:00 now (541 against 169.5). The launch's trend
    run moved the level by a ratio of 3.6, and the spike, scored
    against an expectation that already carried the launch moved by that ratio
    again, under a band widened by it too, read as the launch."""
    newest = 24 * 26 + 14
    rates = [
        _quiet_night_busy_day(hour) * (1.0 if hour >= newest - 108 else 0.005)
        for hour in range(newest + 1)
    ]
    rates[newest] *= 4

    rows = _newest_bucket_rows(rates, seed=1)

    assert [(row.kind, row.direction) for row in rows] == [("phase", "spike")]


def test_an_outage_inside_a_drop_run_keeps_its_row() -> None:
    """Three days after the series fell by 30%, it went to zero at 03:00
    (against an expectation of 18.4, z = -4.3). The run's added shape, the
    median move of -31 an hour, was more than that hour's whole level, so
    ``max(expected + delta, 0)`` explained a fall to nothing, and the outage
    never reached ``_collapse_outage_runs``. The run's moves fit the scaled
    shape, which the expectation already carries in full."""
    newest = 24 * 26 + 3
    rates = [
        _quiet_night_busy_day(hour) * (0.7 if hour >= newest - 72 else 1.0)
        for hour in range(newest + 1)
    ]
    rates[newest] = 0.0

    rows = _newest_bucket_rows(rates, seed=1)

    assert [(row.direction, row.actual_count) for row in rows] == [("drop", 0.0)]


PRODUCTION_SETTINGS = AnomalyDetectionSettings(
    baseline_window_buckets=14,
    min_history_buckets=7,
    sigma_threshold=4.0,
    min_expected_count=50,
)


def test_a_drop_in_busy_hours_only_folds_into_its_trend_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hours 09-16 fell to 40% for good, on a series running 200 an hour at
    night and 1,000 by day. Only a third of the day moved, so the run never
    read its size off the raw moves, and the trend's move, an average over
    the whole day (x0.8), was far smaller than the busy hours' own (x0.4): a
    busy hour of the sustained drop read as another incident on days three and
    four (hours +63 and +84, 392 against 680.4 at 15:00), and alerted again.
    Each busy hour is now judged by the move it kept the days before. Scanned
    every 3 hours for 6 days the way production scans, no head row inside the
    run is left unfolded. Only the scans whose head is one of those two hours
    are run: the whole six-day sweep took a minute."""
    start = datetime(2026, 1, 5, tzinfo=UTC)  # a Monday
    total_hours = 24 * 28
    step_hour = total_hours - 24 * 6

    def rate(hour: int) -> float:
        busy = step_hour <= hour and 9 <= hour % 24 < 17
        return 5 * _quiet_night_busy_day(hour) * (0.4 if busy else 1.0)

    rng = random.Random(3)
    counts = [float(max(0, round(rng.gauss(rate(h), sqrt(rate(h)))))) for h in range(total_hours)]

    verdicts: list[tuple[datetime, bool]] = []
    explained_by_shift = anomaly_detector._explained_by_shift

    def recording(anomaly: DetectedAnomaly, *rest: Any) -> bool:
        verdict = explained_by_shift(anomaly, *rest)
        verdicts.append((anomaly.bucket, verdict))
        return verdict

    monkeypatch.setattr(anomaly_detector, "_explained_by_shift", recording)

    unfolded_heads: list[int] = []
    for end_hour in (step_hour + 63 + 3, step_hour + 84 + 3):
        verdicts.clear()
        detect_anomalies(
            [
                SeriesPoint(bucket=start + timedelta(hours=hour), count=counts[hour])
                for hour in range(max(0, end_hour - 534), end_hour)
            ],
            interval=timedelta(hours=1),
            evaluation_start=start + timedelta(hours=end_hour - 30),
            evaluation_end=start + timedelta(hours=end_hour),
            settings=PRODUCTION_SETTINGS,
            settling_buckets=2,
        )
        head = start + timedelta(hours=end_hour - 3)
        if (head, False) in verdicts:
            unfolded_heads.append(end_hour - 3 - step_hour)

    assert unfolded_heads == []


def test_a_spike_days_after_a_launch_keeps_its_row_at_production_volume() -> None:
    """At 1,000 an hour by day, four days after a launch from a trickle, a x3
    spike at 14:00 (2,051 against 755) was folded into the launch's run. No
    pre-launch count clears the volume floor, so the run read the launch as a
    flat addition, which fits a scaling badly: its seasonal profile was left
    over as scatter of 14 noise units, and that scatter, as the band's floor,
    came to 476 around the spike."""
    newest = 24 * 26 + 14
    rates = [
        5 * _quiet_night_busy_day(hour) * (1.0 if hour >= newest - 100 else 0.01)
        for hour in range(newest + 1)
    ]
    rates[newest] *= 3

    rows = _newest_bucket_rows(rates, seed=1, settings=PRODUCTION_SETTINGS)

    assert [(row.kind, row.direction) for row in rows] == [("phase", "spike")]


def test_phase_expectation_relevels_within_one_short_cycle() -> None:
    """with the level averaged over the FULL phase period, an
    hour-of-week baseline anchors ``median(factors) * current_level`` to a 7-day
    trailing mean, so a step change keeps clearing the sigma bar for days
    (measured: still flagging 71h later, and 106-152h on production series).
    Averaging over the shortest seasonal cycle re-levels within that cycle."""
    shift_hour = 24 * 25
    counts = [
        float(_weekly_pattern_count(hour)) * (0.5 if hour >= shift_hour else 1.0)
        for hour in range(24 * 28)
    ]
    interval = timedelta(hours=1)

    slots = list(range(len(counts)))  # contiguous grid: slot == list index

    def phase_at(offset: int, *, level_window: int | None = None) -> DetectedAnomaly | None:
        idx = shift_hour + offset
        period = _select_phase_period(interval, slots[idx])
        assert period == 24 * 7  # the hour-of-week baseline is what regressed
        return _phase_anomaly_at(
            counts,
            slots,
            idx,
            SeriesPoint(bucket=_bucket(idx), count=counts[idx]),
            period,
            SETTINGS,
            level_window=level_window
            if level_window is not None
            else _phase_level_window(interval, period),
            poisson=True,
        )

    # The incident itself is still reported.
    assert phase_at(1) is not None
    # A day later the baseline has followed the new level — no re-fire.
    for offset in (24, 30, 48, 71):
        assert phase_at(offset) is None
        # ... whereas the full-period level window kept flagging the same
        # unchanged level for days. This is the regression being fixed.
        assert phase_at(offset, level_window=24 * 7) is not None


def test_trend_rows_never_report_expectation_below_the_volume_gate() -> None:
    """the trend path gated on the deseasonalized trend but
    persisted a different quantity as ``expected_count`` — a per-bucket
    reconstruction that could fall below (even to 0.00 on) a project whose
    configured floor is 50. Every surfaced row must clear the floor the user set,
    as the phase and rolling paths already do."""
    start = datetime(2026, 7, 1, tzinfo=UTC)
    settings = AnomalyDetectionSettings(
        baseline_window_buckets=14,
        min_history_buckets=7,
        sigma_threshold=4.0,
        min_expected_count=50,
    )
    for low, high, shift_day in ((10, 800, 20), (5, 900, 21), (20, 600, 22), (40, 400, 25)):
        points = [
            SeriesPoint(
                bucket=start + timedelta(hours=index),
                count=(low if index < 24 * shift_day else high)
                * (1.0 + 0.15 * ((index % 24) / 24.0))
                + (index * 7919 % 11) / 10.0,
            )
            for index in range(24 * 30)
        ]

        anomalies = detect_anomalies(
            points,
            interval=timedelta(hours=1),
            evaluation_start=start + timedelta(hours=24 * (shift_day - 1)),
            evaluation_end=start + timedelta(hours=24 * 30),
            settings=settings,
        ).anomalies

        assert any(anomaly.kind == "trend" for anomaly in anomalies)
        assert all(anomaly.expected_count >= settings.min_expected_count for anomaly in anomalies)


def test_identical_series_share_one_stl_fit() -> None:
    """The robust MSTL fit is the dominant scan cost and a PURE
    function of (series, grid), so identical series must be fitted once.

    This is not hypothetical: a scan whose platform column carries a single
    value (an iOS-only scan) produces a platform-parity ratio of exactly 1.0 for
    every scope, and the parity path has no volume gate to skip them — so the
    same decomposition was recomputed once per scope, every run.
    """
    interval = timedelta(hours=1)
    counts = [float(_daily_pattern_count(hour)) for hour in range(24 * 24)]

    anomaly_detector._fit_components_cached.cache_clear()
    first = _fit_components(counts, interval=interval)
    assert first is not None
    assert anomaly_detector._fit_components_cached.cache_info().misses == 1

    # An equal-but-distinct list is the same key: one fit, shared result.
    second = _fit_components(list(counts), interval=interval)
    assert second is first
    assert anomaly_detector._fit_components_cached.cache_info().hits == 1

    # A series that differs anywhere is a different key — no stale reuse.
    changed = list(counts)
    changed[17] += 1.0
    third = _fit_components(changed, interval=interval)
    assert third is not None
    assert third != first
    assert anomaly_detector._fit_components_cached.cache_info().misses == 2

    # ...and so is the same series on a different grid.
    _fit_components(counts, interval=timedelta(minutes=15))
    assert anomaly_detector._fit_components_cached.cache_info().misses == 3


def test_flat_series_decomposition_matches_the_fitted_one() -> None:
    """The flat-series shortcut must reproduce what STL computes, not approximate it.

    A single-platform scan makes every scope's parity ratio exactly 1.0;
    those fits are skipped analytically, so pin the equivalence
    against the real fit rather than trusting the algebra.
    """
    from statsmodels.tsa.seasonal import MSTL

    interval = timedelta(hours=1)
    counts = [1.0] * (24 * 24)

    anomaly_detector._fit_components_cached.cache_clear()
    trend, seasonal, residuals = _fit_components(counts, interval=interval)  # type: ignore[misc]
    assert anomaly_detector._fit_components_cached.cache_info().misses == 1

    fitted = MSTL(counts, periods=(24, 168), stl_kwargs={"robust": True}).fit()
    fitted_seasonal = fitted.seasonal
    fitted_seasonal = fitted_seasonal if fitted_seasonal.ndim == 1 else fitted_seasonal.sum(axis=1)
    assert all(abs(a - b) < 1e-9 for a, b in zip(trend, fitted.trend, strict=True))
    assert all(abs(a - b) < 1e-9 for a, b in zip(seasonal, fitted_seasonal, strict=True))
    assert all(abs(a - b) < 1e-9 for a, b in zip(residuals, fitted.resid, strict=True))

    # And a flat series still raises no anomaly, shortcut or not.
    points = [SeriesPoint(bucket=_bucket(hour), count=1.0) for hour in range(24 * 24)]
    assert (
        detect_anomalies(
            points,
            interval=interval,
            evaluation_start=_bucket(24 * 23),
            evaluation_end=_bucket(24 * 24),
            settings=AnomalyDetectionSettings(
                baseline_window_buckets=14,
                min_history_buckets=7,
                sigma_threshold=3.0,
                min_expected_count=0,
            ),
            fill_gaps=False,
        ).anomalies
        == []
    )


# --------------------------------------------------------------------------
# Phase is a position on the time grid, not a position in the list
# --------------------------------------------------------------------------


def test_uncovered_bucket_does_not_rotate_the_seasonal_phase() -> None:
    """A single missing collection must not change the verdict on a clean series.

    ``expand_series`` drops a bucket the scan never covered, so every later
    bucket moves one position down the list. Selecting same-phase partners by
    list position then compares 17:00 against the previous day's 16:00, and the
    seasonal step between the two hours is scored as a real event. On acme-ios
    with the live settings, deleting one bucket turned 0 anomalies into 2 spikes
    (08-02 05:00 z=+4.7, 08-03 05:00 z=+4.3); on this series it produced a
    z=+35 spike at 09:00 plus three drops at the other shape boundaries.
    """
    hours = 24 * 28
    hole = 24 * 26 + 17  # inside the last three days, so partners straddle it
    points = [point for point in _four_weeks() if point.bucket != _bucket(hole)]
    covered = {_bucket(hour) for hour in range(hours) if hour != hole}

    anomalies = detect_anomalies(
        points,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(hours - 24),  # the whole last day
        evaluation_end=_bucket(hours),
        settings=SETTINGS,
        covered_buckets=covered,
    ).anomalies

    assert anomalies == []

    # ...and the quiet is not bought by going blind: with the same hole present,
    # a 4x spike at the daily peak is still flagged.
    peak_hour = hours - 14  # 10:00 on the last day, normally the daily peak
    spiked = [
        SeriesPoint(
            bucket=_bucket(hour),
            count=_weekly_pattern_count(hour) * (4 if hour == peak_hour else 1),
        )
        for hour in range(hours)
        if hour != hole
    ]

    spike_anomalies = detect_anomalies(
        spiked,
        interval=timedelta(hours=1),
        evaluation_start=_bucket(peak_hour),
        evaluation_end=_bucket(peak_hour + 1),
        settings=SETTINGS,
        covered_buckets=covered,
    ).anomalies

    assert [anomaly.direction for anomaly in spike_anomalies] == ["spike"]


# --------------------------------------------------------------------------
# A silent scope announces once
# --------------------------------------------------------------------------


def _business_hours_count(hour: int) -> float:
    """Emits only during the working day, so its own baseline is full of zeros.

    This is the shape that makes "anchor on the first empty bucket" wrong: the
    run of empty buckets opens on an ordinary evening zero, which is never
    anomalous, so anchoring there drops every anomalous bucket in the run and
    the event dies in silence.
    """
    return 60.0 if 9 <= hour % 24 < 18 else 0.0


_DEATH_HOUR = 24 * 28


def _dying_business_hours_series(horizon: int) -> list[SeriesPoint]:
    return [
        SeriesPoint(
            bucket=_bucket(hour),
            count=0.0 if hour >= _DEATH_HOUR else _business_hours_count(hour),
        )
        for hour in range(horizon)
    ]


def _scan(points: list[SeriesPoint], *, start: int, end: int) -> list[DetectedAnomaly]:
    return detect_anomalies(
        points[:end],
        interval=timedelta(hours=1),
        evaluation_start=_bucket(start),
        evaluation_end=_bucket(end),
        settings=SETTINGS,
    ).anomalies


def test_a_business_hours_event_that_dies_is_announced_once() -> None:
    horizon = _DEATH_HOUR + 24 * 3
    anomalies = _scan(_dying_business_hours_series(horizon), start=_DEATH_HOUR, end=horizon)

    # One row for three days of silence, and it lands on a WORKING hour — the
    # bucket where the scope stopped doing what it normally does, not the
    # midnight zero that merely happens to open the run.
    assert len(anomalies) == 1
    assert anomalies[0].direction == "drop"
    assert 9 <= anomalies[0].bucket.hour < 18


def test_the_outage_announcement_does_not_move_with_the_evaluation_window() -> None:
    """The property an anomaly-derived anchor cannot have.

    Each collection re-evaluates a trailing window that slides forward one
    bucket at a time, and ``_replace_scope_anomalies`` only rewrites rows inside
    it. An anchor chosen from the anomalies of the current pass therefore moves
    with the window: the previous announcement sits outside the rewritten range
    and survives, a new one is written at the window's first anomalous bucket,
    and the outage accumulates a row per scan — the same pile-up the collapse
    exists to remove. Deriving the anchor from the series makes it stable.
    """
    horizon = _DEATH_HOUR + 24 * 4
    points = _dying_business_hours_series(horizon)

    first = _scan(points, start=_DEATH_HOUR, end=_DEATH_HOUR + 24 * 3)
    assert len(first) == 1
    anchor = first[0].bucket

    # A later scan whose window starts AFTER the anchor must find nothing to
    # announce; the row already on record is the announcement.
    later = _scan(points, start=_DEATH_HOUR + 24, end=horizon)
    assert later == []

    # And a scan that still contains the anchor reports the same bucket, not a
    # fresh one nearer the window's start.
    overlapping = _scan(points, start=_DEATH_HOUR, end=horizon)
    assert [a.bucket for a in overlapping] == [anchor]


# --------------------------------------------------------------------------
# A run this pass declines to announce is reported, not silently dropped
# --------------------------------------------------------------------------

# Production geometry. What matters is that ``min_expected_count`` sits ABOVE the
# scope's own small-hours volume: the anchor's phase then cannot clear any
# emission gate, so the announcement is forced downstream of the anchor.
_QUIET_PHASE_SETTINGS = AnomalyDetectionSettings(
    baseline_window_buckets=14,
    min_history_buckets=7,
    sigma_threshold=4.0,
    min_expected_count=50,
)
_QUIET_NIGHT_DEATH_HOUR = 24 * 28 + 2  # 02:00, the first hour of the thin trickle


def _quiet_night_count(hour: int) -> float:
    """Dead 00:00-02:00, a thin ~20/h trickle 02:00-06:00, then ~500/h all day."""
    hour_of_day = hour % 24
    if hour_of_day < 2:
        return 0.0
    if hour_of_day < 6:
        return 20.0
    return 500.0


def _dying_quiet_night_series(horizon: int) -> list[SeriesPoint]:
    return [
        SeriesPoint(
            bucket=_bucket(hour),
            count=0.0 if hour >= _QUIET_NIGHT_DEATH_HOUR else _quiet_night_count(hour),
        )
        for hour in range(horizon)
    ]


def test_an_outage_skipped_by_this_window_is_reported_as_a_suppressed_range() -> None:
    """Declining to announce must be distinguishable from finding nothing.

    The run is gated on its ANCHOR but announced at the first FLAGGED bucket at or
    after it. Here the anchor's own phase expects ~20 events against a
    ``min_expected_count`` of 50, so no path may flag it and the announcement lands
    hours downstream. Once the window has advanced past the anchor the pass emits
    nothing at all — while the announced row is still inside the window a caller
    would clear. An empty anomaly list alone is indistinguishable from "this window
    is clean", so the run comes back as a ``SuppressedRange``: the caller's cue to
    leave those buckets exactly as it found them.
    """
    horizon = _QUIET_NIGHT_DEATH_HOUR + 24
    points = _dying_quiet_night_series(horizon)
    anchor = _bucket(_QUIET_NIGHT_DEATH_HOUR)

    def scan(start_hour: int) -> DetectionResult:
        return detect_anomalies(
            points,
            interval=timedelta(hours=1),
            evaluation_start=_bucket(start_hour),
            evaluation_end=_bucket(horizon),
            settings=_QUIET_PHASE_SETTINGS,
        )

    announcing = scan(_QUIET_NIGHT_DEATH_HOUR)
    assert len(announcing.anomalies) == 1
    announced = announcing.anomalies[0].bucket
    # Strictly LATER than the anchor — the premise of the whole defect.
    assert announced > anchor
    # The pass that owns the announcement suppresses nothing: it is writing the row
    # itself, so the caller must be free to rewrite the window normally.
    assert announcing.suppressed_ranges == ()

    # Every window position from the bucket after the anchor through the one after
    # the announcement: nothing is emitted, and the announced bucket is covered.
    for start_hour in range(_QUIET_NIGHT_DEATH_HOUR + 1, _QUIET_NIGHT_DEATH_HOUR + 9):
        result = scan(start_hour)
        assert result.anomalies == []
        assert any(
            suppressed.start <= announced < suppressed.end
            for suppressed in result.suppressed_ranges
        ), f"the announced bucket is unprotected when the window starts at hour {start_hour}"


def test_a_revived_scope_that_dies_again_is_announced_again() -> None:
    """Two outages are two incidents, however close together."""
    revival_hour = _DEATH_HOUR + 24
    second_death_hour = revival_hour + 24
    horizon = second_death_hour + 24 * 2
    points = [
        SeriesPoint(
            bucket=_bucket(hour),
            count=(
                _business_hours_count(hour)
                if hour < _DEATH_HOUR or revival_hour <= hour < second_death_hour
                else 0.0
            ),
        )
        for hour in range(horizon)
    ]

    anomalies = _scan(points, start=_DEATH_HOUR, end=horizon)

    # One drop per outage. The revival also scores — a day of silence pulls the
    # same-phase medians down, so the restored traffic reads as a spike — and
    # those buckets carry a real count, sit in no run of empty buckets, and are
    # deliberately left alone: this collapses outages, not everything near one.
    outages = [anomaly for anomaly in anomalies if anomaly.direction == "drop"]
    assert len(outages) == 2
    assert outages[0].bucket < _bucket(revival_hour) <= outages[1].bucket
    assert all(anomaly.actual_count > 0 for anomaly in anomalies if anomaly.direction != "drop")


def _production_scan(
    counts: list[float],
    end_hour: int,
    *,
    settings: AnomalyDetectionSettings = PRODUCTION_SETTINGS,
    fill_gaps: bool = True,
) -> tuple[dict[int, DetectedAnomaly], dict[int, bool]]:
    """One production scan ending at ``end_hour`` (534 buckets of history, the
    newest 30 scored, 2 settling): its per-bucket rows by hour, and the verdict
    ``_explained_by_shift`` gave each row it judged inside a trend run."""
    verdicts: dict[int, bool] = {}
    explained_by_shift = anomaly_detector._explained_by_shift

    def recording(anomaly: DetectedAnomaly, *rest: Any) -> bool:
        verdict = explained_by_shift(anomaly, *rest)
        verdicts[int((anomaly.bucket - _bucket(0)) / timedelta(hours=1))] = verdict
        return verdict

    anomaly_detector._explained_by_shift = recording  # type: ignore[assignment]
    try:
        result = detect_anomalies(
            [
                SeriesPoint(bucket=_bucket(hour), count=counts[hour])
                for hour in range(max(0, end_hour - 534), end_hour)
            ],
            interval=timedelta(hours=1),
            evaluation_start=_bucket(end_hour - 30),
            evaluation_end=_bucket(end_hour),
            settings=settings,
            fill_gaps=fill_gaps,
            settling_buckets=2,
        )
    finally:
        anomaly_detector._explained_by_shift = explained_by_shift  # type: ignore[assignment]
    rows = {
        int((anomaly.bucket - _bucket(0)) / timedelta(hours=1)): anomaly
        for anomaly in result.anomalies
        if anomaly.kind != "trend"
    }
    return rows, verdicts


def _kept_in_its_run(counts: list[float], head: int, *, age: int) -> bool:
    """Whether the scan ``age`` buckets after ``head`` keeps a row there that
    its trend run judged and did not fold: a row main never has, since main
    folds every same-way row inside a run. A row outside any run is main's
    own and is not counted."""
    rows, verdicts = _production_scan(counts, head + age)
    return head in rows and verdicts.get(head) is False


@pytest.mark.parametrize("hours_in", [14, 108], ids=["launch_day_14h", "monday_noon"])
def test_a_normal_hour_of_a_launch_week_folds_into_its_run(hours_in: int) -> None:
    """An event launched from a trickle on a Thursday, at 1,000 an hour by
    day on weekdays and 30% less at weekends; main folds every one of these
    rows into the launch's run.

    No pre-launch count clears the volume floor, so a bucket's hour can only
    be judged by the amounts the launch added on the days before. On the
    Monday those were Sunday's, Saturday's and Friday's, and their median, a
    weekend's, put a normal Monday noon (906, against a rate of 893) 30% too
    low: it alerted. The added amounts now come from three days, a weekday
    among them, and the bucket is held to the largest. On the launch day
    itself no earlier day has moved, and the trend's added amount lagged the
    launch by hours: 14:00 (977, against a rate of 988) alerted as a spike
    riding it. A run that rose from under the volume floor has no trustworthy
    size there, and the row folds unless it stands out from the hours before
    it."""
    step_hour = 24 * 24  # a Thursday, counting day 0 as a Monday
    rng = random.Random(2)
    rates = [
        5 * _quiet_night_busy_day(hour) * (1.0 if hour >= step_hour else 0.01)
        for hour in range(step_hour + 24 * 6)
    ]
    counts = [float(max(0, round(rng.gauss(rate, sqrt(rate))))) for rate in rates]
    head = step_hour + hours_in

    rows, verdicts = _production_scan(counts, head + 3)

    assert verdicts.get(head, True) is True
    assert head not in rows


_TO_CALENDAR = 72  # hours from ``_bucket(0)``, a Thursday, back to the Monday before it


def _calendar_weekend(hour: int) -> bool:
    return _bucket(hour).weekday() >= 5


def _weekend_launch_counts(scale: float, weekend: float) -> list[float]:
    """A flat 80 an hour, plus traffic busy on weekdays (``_quiet_night_busy_day``
    on the calendar's weekdays, with its weekend weight set to ``weekend``)
    launched on a Saturday; counts up to the Monday noon after it."""
    step_hour = 24 * 30  # Saturday 2026-01-31

    def added(hour: int) -> float:
        rate = 5 * _quiet_night_busy_day(hour + _TO_CALENDAR)
        return rate / 0.7 * weekend if _calendar_weekend(hour) else rate

    rng = random.Random(2)
    rates = [
        scale * (80 + (added(hour) if hour >= step_hour else 0.0)) for hour in range(24 * 33 + 12)
    ]
    return [float(max(0, round(rng.gauss(rate, sqrt(rate))))) for rate in rates]


_LAUNCH_MONDAY = 24 * 32  # Monday 2026-02-02, after the Saturday launch, 00:00


@pytest.mark.parametrize(("scale", "weekend"), [(3.0, 0.5), (10.0, 0.6)])
def test_a_normal_monday_of_a_weekend_launch_week_folds(scale: float, weekend: float) -> None:
    """Weekday-heavy traffic launched on a Saturday; main folds every one of
    these rows into the launch's run. On the Monday the bucket's hour has
    moved on two days, Sunday and Saturday, both weekend days whose added
    traffic is half a weekday's or less, so both the ratio and the added amount
    they predict fall short: a normal Monday 09:00 sat x1.7 over them and
    alerted. The first weekday of a rise that began at the weekend (no day of
    the week before rose, Sunday did, and the Monday's hours from midnight
    still carry it) is held to a wider allowance."""
    counts = _weekend_launch_counts(scale, weekend)

    kept = [
        (head - _LAUNCH_MONDAY, age)
        for head in range(_LAUNCH_MONDAY + 8, _LAUNCH_MONDAY + 16)  # 08:00-15:00
        for age in (3, 8)
        if _kept_in_its_run(counts, head, age=age)
    ]

    assert kept == []


def test_a_burst_past_the_young_allowance_keeps_its_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard for the wider allowance: a burst at Monday 09:00 of the same
    launch week to 3.5 times the largest prediction its change gives still
    keeps its row, in every scan."""
    counts = _weekend_launch_counts(3.0, 0.5)
    head = _LAUNCH_MONDAY + 9
    phases: dict[datetime, PhaseShift | None] = {}
    phase_shift = anomaly_detector._phase_shift

    def recording(expanded: Any, *args: Any, **kwargs: Any) -> PhaseShift | None:
        phase = phase_shift(expanded, *args, **kwargs)
        phases[expanded[args[2]].bucket] = phase
        return phase

    monkeypatch.setattr(anomaly_detector, "_phase_shift", recording)
    _production_scan(counts, head + 3)
    phase = phases[_bucket(head)]
    assert phase is not None
    assert phase.allowance == anomaly_detector._PHASE_SHIFT_YOUNG_ALLOWANCE
    counts[head] = round(3.5 * max(value for value, _ in (*phase.scaled, *phase.added)))

    for age in (3, 8):
        assert _kept_in_its_run(counts, head, age=age), age


@pytest.mark.parametrize(
    ("rise", "seed", "to_calendar", "start_day", "day", "hour", "burst"),
    [
        # Weekdays of ``_quiet_night_busy_day`` itself: a Friday, then a Sunday,
        # whose references all moved but stayed within 3 sigma.
        (1.4, 0, 0, 21, 25, 14, 2.5),
        (1.5, 0, 0, 21, 25, 12, 3.0),
        (1.4, 5, 0, 21, 27, 14, 2.5),
        # On the calendar: a rise from Wednesday 2026-01-21, judged on the
        # Friday after it (references Thursday and Wednesday) and on the
        # Monday (references Sunday and Saturday, with three weekdays before).
        (1.4, 0, _TO_CALENDAR, 20, 22, 14, 2.5),
        (1.4, 3, _TO_CALENDAR, 20, 25, 12, 2.5),
        # The mirror: a rise from Thursday 2026-01-22, judged on the Saturday
        # off Friday and Thursday. Weekdays over-predict a weekend bucket, so
        # the wider allowance has no business there.
        (1.5, 6, _TO_CALENDAR, 21, 23, 14, 2.5),
    ],
)
def test_an_incident_in_the_first_week_of_a_moderate_rise_keeps_its_row(
    rise: float, seed: int, to_calendar: int, start_day: int, day: int, hour: int, burst: float
) -> None:
    """A 40-50% rise on hours of about 100 an hour, and a x2.5-x3 burst days
    into it; main keeps each burst's row. A 40% move at that volume never
    clears 3 sigma, so counting the days that moved beyond their noise called
    the whole first week young, and its wider allowance folded the bursts.
    Only the first weekday of a rise that began at the weekend is held to it,
    and none of these is one."""
    rng = random.Random(seed)
    rates = [
        0.5 * _quiet_night_busy_day(h + to_calendar) * (rise if h >= 24 * start_day else 1.0)
        for h in range(24 * (day + 2))
    ]
    counts = [float(max(0, round(rng.gauss(rate, sqrt(rate))))) for rate in rates]
    head = 24 * day + hour
    counts[head] = round(counts[head] * burst)

    for age in (3, 8):
        assert _kept_in_its_run(counts, head, age=age), age


@pytest.mark.parametrize(("seed", "hour"), [(1, 8), (1, 11), (1, 14), (2, 17)])
def test_a_burst_on_the_monday_after_a_launch_that_ramped_in_on_friday_keeps_its_row(
    seed: int, hour: int
) -> None:
    """A flat 150 an hour, up a quarter on Friday 2026-01-23 and x1.6 from the
    Saturday; main keeps a x3 burst on the Monday. The Friday, read as a whole
    calendar day against the Friday before, rose beyond its counting noise, so
    the change touched a weekday before the Monday and the usual allowance
    stands, whether or not the bucket's own hour of that Friday cleared the
    15% bar: at 14:00 with seed 1 it did, at the other three it did not."""
    rng = random.Random(seed)
    rates = [
        150.0 * (1.6 if hour >= 24 * 23 else 1.25 if hour >= 24 * 22 else 1.0)
        for hour in range(24 * 27)
    ]
    counts = [float(max(0, round(rng.gauss(rate, sqrt(rate))))) for rate in rates]
    head = 24 * 25 + hour
    counts[head] = round(counts[head] * 3)

    for age in (3, 8):
        assert _kept_in_its_run(counts, head, age=age), age


@pytest.mark.parametrize("minute", [15, 30], ids=["friday_2315", "friday_2330"])
def test_a_monday_after_a_launch_in_fridays_last_hour_keeps_its_row(minute: int) -> None:
    """The launch moved Friday's last bucket, even though its six-hour total
    stayed inside the noise. Keep Monday's row at the usual allowance."""
    saturday = _LAUNCH_MONDAY - 48
    head = _LAUNCH_MONDAY + 11
    rng = random.Random(2)
    rates = []
    for hour in range(head + 13):
        hod = hour % 24
        if hour >= saturday:
            busy = max(0.0, sin((hod - 8) * pi / 10)) if 8 <= hod <= 18 else 0.0
            added = (600 + 7000 * busy) * (0.55 if _calendar_weekend(hour) else 1.0)
        else:
            added = 600 * (1 - minute / 60) if hour == saturday - 1 else 0.0
        rates.append(1600 + added)
    counts = [float(max(0, round(rng.gauss(rate, sqrt(rate))))) for rate in rates]

    for age in (8, 13):
        assert _kept_in_its_run(counts, head, age=age), age


@pytest.mark.parametrize(("seed", "hour", "age"), [(1, 13, 20), (2, 17, 14)])
def test_a_monday_incident_after_a_quiet_prior_week_keeps_its_row(
    seed: int, hour: int, age: int
) -> None:
    """The prior Sunday and Monday ran at half volume. The ordinary weekend
    and Monday that followed only looked like a launch against that low week."""
    head = _LAUNCH_MONDAY + hour
    rng = random.Random(seed)
    rates = [
        2000
        * (80 + 5 * _quiet_night_busy_day(h + _TO_CALENDAR))
        / 680
        * (0.5 if h // 24 in (24, 25) else 1.0)
        for h in range(head + age)
    ]
    counts = [float(max(0, round(rng.gauss(rate, sqrt(rate))))) for rate in rates]
    counts[head] *= 4

    assert _kept_in_its_run(counts, head, age=age)


@pytest.mark.parametrize(
    ("volume", "rollback", "age"), [(2000, False, 3), (10000, False, 8), (10000, True, 3)]
)
def test_a_monday_incident_after_two_quiet_prior_weeks_keeps_its_row(
    volume: float, rollback: bool, age: int
) -> None:
    """Both prior weeks' Saturday, Sunday and Monday (or only their Mondays,
    under a weekend launch rolled back on Sunday evening) ran at half volume.
    The ordinary Monday rose against both weeks, but not against the weekdays
    just before it, so a x3.5 burst keeps its row."""
    head = _LAUNCH_MONDAY + 13
    low_days = (18, 25) if rollback else (16, 17, 18, 23, 24, 25)
    rng = random.Random(2)
    rates = []
    for h in range(head + age):
        weight = 5 * _quiet_night_busy_day(h + _TO_CALENDAR)
        rate = volume * (80 + weight) / 680 * (0.5 if h // 24 in low_days else 1.0)
        if rollback and 24 * 30 <= h < 24 * 31 + 22:
            rate += volume * weight / 680 / 0.7 * 0.5
        rates.append(rate)
    counts = [float(max(0, round(rng.gauss(rate, sqrt(rate))))) for rate in rates]
    counts[head] = round(counts[head] * 3.5)

    assert _kept_in_its_run(counts, head, age=age)


@pytest.mark.parametrize(("volume", "age"), [(10000, 3), (10000, 8)])
def test_a_monday_burst_after_a_friday_rise_masked_by_a_high_prior_friday_keeps_its_row(
    volume: float, age: int
) -> None:
    """The prior week's Friday ran at twice its volume; this Friday rose a
    quarter, a Friday launch, before x1.6 at the weekend and x1.8 on Monday.
    Against the high Friday it did not rise, but against the Friday two weeks
    back it did, so a x2.5 burst on the Monday keeps its row."""
    head = _LAUNCH_MONDAY + 13
    rng = random.Random(2)
    rates = []
    for h in range(head + age):
        day = h // 24
        rate = volume * (
            2.0
            if day == 22
            else 1.25
            if day == 29
            else 1.6
            if day in (30, 31)
            else 1.8
            if day >= 32
            else 1.0
        )
        rates.append(rate)
    counts = [float(max(0, round(rng.gauss(rate, sqrt(rate))))) for rate in rates]
    counts[head] = round(counts[head] * 2.5)

    assert _kept_in_its_run(counts, head, age=age)


def test_a_burst_on_the_monday_after_a_one_day_weekend_spike_keeps_its_row() -> None:
    """Sunday 2026-02-01 ran at twice its volume for the day (a holiday or a
    promo) and Monday was back to normal; main keeps a x3 burst at Monday
    10:00 once its run reaches it. Read off that Sunday alone the bucket
    looked like a weekend launch's Monday, but the Monday's hours from
    midnight carry no rise, so the usual allowance stands and no later scan
    folds the row."""
    rng = random.Random(2)
    rates = [
        3 * (80 + 5 * _quiet_night_busy_day(hour + _TO_CALENDAR)) * (2.0 if hour // 24 == 31 else 1)
        for hour in range(24 * 33 + 12)
    ]
    counts = [float(max(0, round(rng.gauss(rate, sqrt(rate))))) for rate in rates]
    head = _LAUNCH_MONDAY + 10
    counts[head] = round(counts[head] * 3)

    for age in (12, 14):
        assert _kept_in_its_run(counts, head, age=age), age


@pytest.mark.parametrize("weeks", [2, 1])
def test_a_weekend_after_a_quiet_prior_week_is_no_weekend_launch(
    monkeypatch: pytest.MonkeyPatch, weeks: int
) -> None:
    """The whole week before ran at half its volume, Saturday to Friday, and
    this weekend and Monday are ordinary. Against that week alone they rise,
    and the weekdays just before them sit low too, so only the week before
    it shows there was no launch: the gate stays closed on every Monday hour.
    Checked against one prior week only, it opens."""
    monkeypatch.setattr(anomaly_detector, "_WEEKEND_LAUNCH_BASELINE_WEEKS", weeks)
    rng = random.Random(1)
    rates = [
        2000
        * (80 + 5 * _quiet_night_busy_day(hour + _TO_CALENDAR))
        / 680
        * (0.5 if 23 <= hour // 24 < 30 else 1.0)
        for hour in range(24 * 35)
    ]
    counts = [float(max(0, round(rng.gauss(rate, sqrt(rate))))) for rate in rates]
    # Asked directly, as ``_phase_shift`` asks it, for every Monday hour the
    # gate can open on: no scan of this series reaches it through a run.
    answers = [
        anomaly_detector._first_weekday_of_a_weekend_launch(
            _bucket(head),
            head,
            interval=timedelta(hours=1),
            cycle=24,
            period=24 * 7,
            count_at=lambda slot: counts[slot] if 0 <= slot < len(counts) else None,
            moved=lambda count, before: (
                count > before
                and max(count, before) >= PRODUCTION_SETTINGS.min_expected_count
                and anomaly_detector._departs_from_pre_shift(count, before)
            ),
            variance=lambda value: max(value, 0.0) + 1.0,
        )
        for head in range(24 * 32 + 6, 24 * 33)
    ]

    assert any(answers) == (weeks == 1)


@pytest.mark.parametrize(
    "interval", [timedelta(minutes=15), timedelta(hours=1), timedelta(hours=6)]
)
def test_every_scan_loads_the_history_the_weekend_launch_gate_reads(interval: timedelta) -> None:
    """The gate reads up to 20 days before Monday midnight. The last scan that
    still scores a Monday's last bucket ends 30 buckets past it and loads
    ``required_history_buckets`` before its 30-bucket window. The margin is a
    single bucket on the hourly and 15-minute grids, so a change to either
    side would make the gate's answer depend on the scan end."""
    cycle = timedelta(days=1) // interval
    loaded = required_history_buckets(interval, PRODUCTION_SETTINGS) + 30
    # From day -20's midnight to the end of the latest scan scoring Monday's
    # last bucket: 20 days, that Monday's cycle - 1 buckets before it, and 30.
    assert loaded >= 20 * cycle + (cycle - 1) + 30


@pytest.mark.parametrize(
    ("change", "incident", "offset"),
    [
        # Busy hours doubled; a week and 12 hours on, a x2 spike at noon.
        (lambda hour: 2.0 if 9 <= hour % 24 < 17 else 1.0, 2.0, 24 * 7 + 12),
        # The whole day halved; a week and 14 hours on, an outage.
        (lambda hour: 0.5, 0.0, 24 * 7 + 14),
    ],
    ids=["spike_after_busy_hours_doubled", "outage_after_halving"],
)
def test_an_incident_a_week_after_a_step_folds_as_on_main_in_every_scan(
    change: Any, incident: float, offset: int
) -> None:
    """A week after a step, the bucket's partner one period earlier already
    carries the step. Applying the moves its own hour made on the days
    before (read against partners from before the step) counted the step
    twice; reading the step's settled pairs instead let a second step the
    same way, a week or so after the first, alert for half a day. From
    counts at or before the bucket, an incident riding a step a week on and
    such a second step look alike, so the row folds into its run, as on
    main, and does so in every scan: no scan keeps it and a later one folds
    it."""
    step_hour = 24 * 20
    head = step_hour + offset
    rng = random.Random(1)
    rates = [
        5 * _quiet_night_busy_day(hour) * (change(hour) if hour >= step_hour else 1.0)
        for hour in range(head + 13)
    ]
    rates[head] *= incident
    counts = [float(max(0, round(rng.gauss(rate, sqrt(rate))))) for rate in rates]

    for age in (3, 12):
        assert not _kept_in_its_run(counts, head, age=age), age


def test_a_second_drop_riding_a_busy_hours_drop_keeps_its_row() -> None:
    """Busy hours fell to 40% for good; three and a half days on, noon fell
    by 60% again (156 against an expected 302 for that hour). Judged with a
    band from the per-bucket baseline, widened by the partner's full
    pre-change level, the second drop read as the first one and was folded
    once the run reached it (from the twelfth hour on). Now the row stays."""
    step_hour = 24 * 22
    head = step_hour + 24 * 3 + 12
    rng = random.Random(1)
    rates = [
        5 * _quiet_night_busy_day(hour) * (0.4 if hour >= step_hour and 9 <= hour % 24 < 17 else 1)
        for hour in range(head + 13)
    ]
    rates[head] *= 0.4
    counts = [float(max(0, round(rng.gauss(rate, sqrt(rate))))) for rate in rates]

    for age in (3, 12):
        rows, _verdicts = _production_scan(counts, head + age)
        assert head in rows, age


def test_a_fall_to_zero_folds_on_a_lane_without_a_volume_floor() -> None:
    """A ratio around 0.5 (a parity lane: fractional, min_expected_count 0)
    fell to exactly 0 in its busy hours, for good. Two days on, the hour's
    own raw counts predicted 0 for it, but a zero was only explained by a
    prediction under the volume floor, and ``0 < 0`` never held: every zero
    of the change kept a row of its own, where main folds them."""
    step_hour = 24 * 24
    rng = random.Random(1)
    ratios = []
    for hour in range(step_hour + 61):
        level = 0.5 * (1 + 0.3 * sin((hour % 24 - 6) / 24 * 2 * pi))
        ratio = max(0.0, rng.gauss(level, 0.03))
        ratios.append(0.0 if hour >= step_hour and 9 <= hour % 24 < 17 else ratio)
    head = step_hour + 57

    rows, verdicts = _production_scan(
        ratios,
        head + 3,
        settings=replace(PRODUCTION_SETTINGS, min_expected_count=0),
        fill_gaps=False,
    )

    assert verdicts.get(head, True) is True
    assert head not in rows


def _step_with_incident(
    change: Any, step_hour: int, incident_hour: int, factor: float, hours: int, seed: int
) -> list[float]:
    rng = random.Random(seed)
    rates = [
        5 * _quiet_night_busy_day(hour) * (change(hour) if hour >= step_hour else 1.0)
        for hour in range(incident_hour + 31 + hours)
    ]
    for hour in range(incident_hour, incident_hour + hours):
        rates[hour] *= factor
    return [float(max(0, round(rng.gauss(rate, sqrt(rate))))) for rate in rates]


@pytest.mark.parametrize(
    ("change", "start", "factor", "hours", "seed"),
    [
        # Busy hours doubled; a week on, 09:00-12:00 doubled again.
        (lambda hour: 2.0 if 9 <= hour % 24 < 17 else 1.0, 9, 2.0, 4, 2),
        # Busy hours fell to 40%; a week on, 09:00-12:00 fell by 70% again.
        (lambda hour: 0.4 if 9 <= hour % 24 < 17 else 1.0, 9, 0.3, 4, 2),
        # The whole day doubled; a week on, 00:00-02:00 doubled again.
        (lambda hour: 2.0, 0, 2.0, 3, 3),
    ],
    ids=["busy_hours_doubled", "busy_hours_dropped", "whole_day_doubled"],
)
def test_an_incident_in_the_first_hours_a_week_after_a_step_folds_as_on_main(
    change: Any, start: int, factor: float, hours: int, seed: int
) -> None:
    """A week after a step, an incident in the change's first hours a period
    on. Judged against the step's settled pairs (none yet for its first hour,
    then the incident's own earlier hours), it either explained itself or
    was kept, and a second step the same way was kept alike. The two cannot
    be told apart from counts at or before the bucket, so every hour folds
    into its run, as on main."""
    step_hour = 24 * 20
    incident_hour = step_hour + 24 * 7 + start
    counts = _step_with_incident(change, step_hour, incident_hour, factor, hours, seed)

    for head in range(incident_hour, incident_hour + hours):
        assert not _kept_in_its_run(counts, head, age=3), head - incident_hour


def test_a_deep_drop_days_after_a_halving_gives_the_same_verdict_in_every_scan() -> None:
    """Eight days after the series halved, noon fell by 70% more (139 against
    a partner of 481). With no first-period moves to read, the trend's move
    sized the row, and a refit moved it: the row folded in most scans and
    was kept in a few. The bucket's partner carries the halving, so the row
    folds into its run, as on main, in every scan."""
    step_hour = 24 * 20
    head = step_hour + 24 * 8 + 12
    counts = _step_with_incident(lambda hour: 0.5, step_hour, head, 0.3, 1, 2)

    for age in (3, 14, 24):
        assert not _kept_in_its_run(counts, head, age=age), age


def test_a_normal_hour_after_a_one_off_on_its_partner_day_folds() -> None:
    """Busy hours fell to 40% for good on a Friday; the day a week before
    that hour's partner had run 60% above normal (a promo). Monday 13:00
    (376, a normal hour of the drop) was predicted as that inflated partner
    scaled by the drop, 607, and alerted. The partner is now replaced by
    the median of its hour over the weeks before when it departs from it
    against the run's way."""
    step_hour = 24 * 24
    rng = random.Random(1)
    rates = [
        5
        * _quiet_night_busy_day(hour)
        * (0.4 if hour >= step_hour and 9 <= hour % 24 < 17 else 1.0)
        * (1.6 if step_hour - 72 <= hour < step_hour - 48 else 1.0)
        for hour in range(step_hour + 24 * 5)
    ]
    counts = [float(max(0, round(rng.gauss(rate, sqrt(rate))))) for rate in rates]

    for head in (step_hour + 109, step_hour + 112):
        rows, verdicts = _production_scan(counts, head + 3)
        assert verdicts.get(head, True) is True, head - step_hour
        assert head not in rows, head - step_hour


def _hourly_counts(rate: Any, hours: int, seed: int) -> list[float]:
    rng = random.Random(seed)
    return [float(max(0, round(rng.gauss(rate(h), sqrt(rate(h)))))) for h in range(hours)]


@pytest.mark.parametrize(
    ("first", "second", "busy_only", "days_apart", "seed"),
    [
        (2.0, 2.0, False, 7, 1),
        (2.0, 2.0, False, 10, 1),
        (0.4, 0.4, True, 7, 1),
    ],
    ids=["doubled_twice_a_week_apart", "doubled_twice_ten_days_apart", "busy_hours_dropped_twice"],
)
def test_a_second_step_a_week_or_more_after_the_first_folds(
    first: float, second: float, busy_only: bool, days_apart: int, seed: int
) -> None:
    """A staged rollout: the series doubled, and a week (or ten days) later it
    doubled again. Main folds every row of the second step into its run. Read
    against the first step's settled pairs, or against the partner unmoved
    when there were none yet, the second step's first hours read as an
    incident riding the first, and most of its first half-day alerted. From
    counts at or before the bucket the two cannot be told apart, so a bucket
    whose partner already carries the change folds into its run."""
    step_hour = 24 * 17
    second_hour = step_hour + 24 * days_apart

    def rate(hour: int) -> float:
        moved = not busy_only or 9 <= hour % 24 < 17
        factor = 1.0
        if moved and hour >= step_hour:
            factor = first * (second if hour >= second_hour else 1.0)
        return 5 * _quiet_night_busy_day(hour) * factor

    counts = _hourly_counts(rate, second_hour + 15, seed)

    kept_in_run = [
        head - second_hour
        for head in range(second_hour, second_hour + 12)
        if _kept_in_its_run(counts, head, age=3)
    ]

    assert kept_in_run == []


@pytest.mark.parametrize(
    ("surge_days", "seed", "heads"),
    [
        # The Mondays one and two weeks before; four days into the drop.
        ((21, 14), 1, (108, 109, 110, 112)),
        # The Thursdays one and two weeks before a Thursday step: its first day.
        ((17, 10), 1, (15, 16)),
        ((17, 10), 2, (16, 22)),
    ],
    ids=["two_monday_promos", "two_thursday_promos", "two_thursday_promos_seed2"],
)
def test_two_one_off_weeks_against_a_drop_fold_in_every_scan(
    surge_days: tuple[int, int], seed: int, heads: tuple[int, ...]
) -> None:
    """Busy hours fell to 40% for good on a Thursday; the same weekday in each
    of the two weeks before had run 60% above normal all day (a two-week
    campaign). The median of the partner and those two weeks was the surge
    itself, so a normal hour of the drop was predicted from it and alerted
    (Monday 13:00: 360 against 570-618). On the step's own weekday there is
    nothing to read yet and the trend's move sized the row instead, which
    alerted in the first scans and folded in later ones. Main folds them
    all into the run, in every scan."""
    step_hour = 24 * 24

    def rate(hour: int) -> float:
        busy = hour >= step_hour and 9 <= hour % 24 < 17
        surged = any(24 * day <= hour < 24 * (day + 1) for day in surge_days)
        return 5 * _quiet_night_busy_day(hour) * (0.4 if busy else 1.0) * (1.6 if surged else 1.0)

    counts = _hourly_counts(rate, step_hour + max(heads) + 31, seed)

    for hours_in in heads:
        head = step_hour + hours_in
        kept = [age for age in (3, 6, 9, 12, 18, 24, 30) if _kept_in_its_run(counts, head, age=age)]
        assert kept == [], hours_in


def _wandering(rng: random.Random, calm: float, wild: float, share: float) -> float:
    """A day-to-day wobble far wider than counting noise: a lognormal factor
    of spread ``calm``, and ``wild`` on a ``share`` of the hours."""
    return float(exp(rng.gauss(0, wild if rng.random() < share else calm)))


def _counts_around(rng: random.Random, rates: list[float]) -> list[float]:
    return [
        float(max(0, round(rng.gauss(rate, sqrt(rate))))) if rate > 0 else 0.0 for rate in rates
    ]


@pytest.mark.parametrize(("seed", "head"), [(2, 619), (4, 603)])
def test_an_hour_a_day_past_a_launch_from_nothing_folds_without_a_volume_floor(
    seed: int, head: int
) -> None:
    """A lane without a volume floor (``min_expected_count`` 0) went from
    nothing to about 40 an hour two days ago, wandering widely from hour to
    hour. The launch's trend run gave a flat added amount, the per-bucket
    expectation was still 0, and an ordinary hour of the launch (114 or 302)
    read as an incident riding it, and alerted. Main folds it into the run.
    The series has no two weeks of day-on-day pairs to say how far it
    wanders, so nothing stands out yet, and the row folds."""
    rng = random.Random(seed)
    hours = 24 * 26
    launch = hours - 48
    rates = [
        0.0 if hour < launch else 40 * _wandering(rng, 0.25, 0.7, 0.2) for hour in range(hours)
    ]
    counts = _counts_around(rng, rates)

    rows, verdicts = _production_scan(
        counts, head + 3, settings=replace(PRODUCTION_SETTINGS, min_expected_count=0)
    )

    assert not (head in rows and verdicts.get(head) is False)


def test_an_ordinary_hour_of_a_held_drop_on_a_wandering_series_folds() -> None:
    """A series that wanders by about 40% from hour to hour, far beyond its
    counting noise, halved four days ago and stayed there. At 12:00 on the
    third day of the halving (179 against an expectation of 403) the hour sat
    more than x1.5 below what its own hour's moves predicted, and kept a row
    of its own inside the drop's run, as if an outage rode the drop: the
    prediction's band knew only counting noise. Measured against how far
    this series wanders from day to day, the hour does not stand out from
    the hours before it, and it folds, as on main."""
    rng = random.Random(4)
    hours = 24 * 27
    step = hours - 96
    rates = [
        5 * _quiet_night_busy_day(hour) * (0.5 if hour >= step else 1.0) * exp(rng.gauss(0, 0.4))
        for hour in range(hours)
    ]
    counts = _counts_around(rng, rates)
    head = 612

    rows, verdicts = _production_scan(counts, head + 3)

    assert not (head in rows and verdicts.get(head) is False)


def test_hours_of_a_second_step_after_a_launch_are_its_run() -> None:
    """An event launched from nothing four days ago and doubled daily (5%,
    10%, 25%, 50% of full volume), then went x2.5 at 04:00 today and held.
    The hour's references are the launch's own added amounts on the days
    before, at most yesterday's level, so every later hour of the second
    step (769 to 1,276 against at most 307 to 504) sat x2.5 past them and
    read as an incident riding the launch, hour after hour. The hours before
    each had moved just as far, so none stands out from them: every hour
    the run sizes is explained, and the second step stays one trend row."""
    rng = random.Random(1)
    hours = 24 * 26
    step = hours - 20
    launch = step - 96
    levels = (0.05, 0.1, 0.25, 0.5)

    def rate(hour: int) -> float:
        if hour < launch:
            return 0.0
        level = levels[-1] * 2.5 if hour >= step else levels[(hour - launch) // 24]
        return 5 * _quiet_night_busy_day(hour) * level

    counts = _counts_around(rng, [rate(hour) for hour in range(hours)])
    points = [SeriesPoint(bucket=_bucket(hour), count=counts[hour]) for hour in range(hours)]
    expanded = expand_series(points, interval=timedelta(hours=1), end_exclusive=_bucket(hours))
    components = _fit_components([point.count for point in expanded], interval=timedelta(hours=1))
    assert components is not None
    run = _detect_trend_shift(
        expanded,
        components,
        evaluation_start=_bucket(hours - 30),
        settings=PRODUCTION_SETTINGS,
        interval=timedelta(hours=1),
    )

    unexplained = []
    for hour in range(step, hours):
        size = run.shift_sizes.get(_bucket(hour))
        if size is None:
            continue
        row = DetectedAnomaly(
            bucket=_bucket(hour),
            actual_count=counts[hour],
            expected_count=counts[hour - 24],
            stddev=10.0,
            z_score=5.0,
            direction="spike",
            effective_stddev=10.0,
        )
        if not anomaly_detector._explained_by_shift(row, size, PRODUCTION_SETTINGS):
            unexplained.append(hour - step)

    assert len(run.shift_sizes) > 10
    assert unexplained == []


def _standout_at_head(
    counts: list[float],
    *,
    interval: timedelta,
    period: int,
    loaded_from: int,
    history: int,
    partner: float | None = None,
    rising: bool = True,
) -> float | None:
    """``_standout`` for the last bucket, as a scan that loaded ``counts``
    from ``loaded_from`` on sees it, with ``history`` buckets guaranteed, its
    own move taken against ``partner`` when one is given."""
    start = datetime(2026, 1, 1, tzinfo=UTC)
    expanded = [
        SeriesPoint(bucket=start + interval * index, count=count)
        for index, count in enumerate(counts)
    ][loaded_from:]
    slots = list(range(loaded_from, len(counts)))
    index_by_slot = {slot: index for index, slot in enumerate(slots)}
    here = len(expanded) - 1
    return anomaly_detector._standout(
        expanded,
        slots,
        index_by_slot,
        here,
        cycle=anomaly_detector._phase_level_window(interval, period),
        period=period,
        rising=rising,
        min_level=0.0,
        noise_floor=1.0,
        earliest_slot=slots[here] - history,
        partner=partner,
    )


@pytest.mark.parametrize(
    ("interval", "period"),
    [(timedelta(hours=1), 168), (timedelta(days=1), 7)],
)
def test_the_standout_reads_only_the_history_every_scan_loads(
    interval: timedelta, period: int
) -> None:
    """A later scan loads less history before the bucket than its first one
    did; the gate must read the same value either way, or the bucket's verdict
    flips as it ages through the window. Daily data has too little guaranteed
    history for the scatter, so its rows fold, as on main."""
    rng = random.Random(7)
    counts = [float(200 + rng.randint(-20, 20)) for _ in range(1_000)]
    counts[-1] = 900.0
    history = anomaly_detector._MIN_PHASE_CYCLES * period
    head = len(counts) - 1
    first_scan = _standout_at_head(
        counts, interval=interval, period=period, loaded_from=0, history=history
    )
    last_scan = _standout_at_head(
        counts, interval=interval, period=period, loaded_from=head - history, history=history
    )

    assert first_scan == last_scan
    if interval == timedelta(days=1):
        assert first_scan is None
    else:
        assert first_scan is not None and first_scan > anomaly_detector._STANDOUT_MIN_SPREAD


def _held_a_one_off_at(counts: list[float], head: int, *, rising: bool) -> tuple[bool, float]:
    """Whether ``head``'s partner a week earlier held a one-off against a run
    that way, and the typical partner it is then measured against."""
    partner, weeks = counts[head - 168], (counts[head - 336], counts[head - 504])
    held = anomaly_detector._held_a_one_off(
        partner, weeks, rising=rising, noise_floor=1.0, poisson=True
    )
    return held, anomaly_detector._typical_partner(partner, weeks, rising=rising)


_BURST_HOUR = 24 * 25 + 14


def _wandering_burst_counts() -> list[float]:
    """A series wandering by about 30% from hour to hour that burst to 30
    times its level for two hours at ``_BURST_HOUR``. Its partner a week
    before sat at 1/1.7 of the higher of the same hour two and three weeks
    before."""
    rng = random.Random(1)
    rates = [
        5 * _quiet_night_busy_day(hour) * exp(rng.gauss(0, 0.3)) for hour in range(_BURST_HOUR + 12)
    ]
    rates[_BURST_HOUR] *= 30
    rates[_BURST_HOUR + 1] *= 30
    counts = _counts_around(rng, rates)
    weeks = (counts[_BURST_HOUR - 336], counts[_BURST_HOUR - 504])
    counts[_BURST_HOUR - 168] = float(round(max(weeks) / 1.7))
    return counts


def test_a_burst_whose_partner_held_a_one_off_keeps_its_row_in_every_scan() -> None:
    """A series that wanders by about 30% from hour to hour burst to 30
    times its level for two hours. The burst is a trend run of its own, and
    its first hour's partner a week before sat 40% under the same hour in
    the weeks before it: on a series that wanders that far, a partner
    reads as having held a one-off on many ordinary hours. Such a bucket has
    no trustworthy size, and its row folded into the run, every scan: the
    burst had no row of its own. It now keeps its row when it stands out
    from the hours before it, measured against the typical partner, in every
    scan."""
    head = _BURST_HOUR
    counts = _wandering_burst_counts()
    held, typical = _held_a_one_off_at(counts, head, rising=True)
    assert held
    assert typical < 2 * counts[head - 168]

    for age in (3, 4, 5, 10):
        assert _kept_in_its_run(counts, head, age=age), age


def test_a_burst_on_a_quiet_lane_without_a_volume_floor_keeps_its_row() -> None:
    """A lane of 30 to 50 an hour, with no volume floor, burst to 12 times
    its level for an hour; its partner a week before had dipped to a third.
    The partner held a one-off, so the bucket had no size and its row folded
    into the burst's own run. It stands out from the hours before it, and
    now keeps its row."""
    rng = random.Random(2)
    head = 24 * 25 + 14
    rates = [30.0 + 20.0 * (hour % 24 >= 8) for hour in range(head + 12)]
    rates[head - 168] *= 0.35
    rates[head] *= 12
    counts = _counts_around(rng, rates)
    assert _held_a_one_off_at(counts, head, rising=True)[0]

    judged = []
    for age in (3, 4, 5, 10, 12):
        rows, verdicts = _production_scan(
            counts, head + age, settings=replace(PRODUCTION_SETTINGS, min_expected_count=0)
        )
        assert head in rows, age
        assert verdicts.get(head) is not True, age
        judged.append(verdicts.get(head))

    assert False in judged


@pytest.mark.parametrize("hours_in", [15, 17])
def test_an_ordinary_hour_of_a_drop_a_week_after_a_one_hour_spike_folds(hours_in: int) -> None:
    """The series halved and held; a week before, the hour had spiked to
    three times its level for that hour alone. Its partner held a one-off,
    so the bucket has no size and only the standout gate can keep its row.
    Measured against that spike, the ordinary hour of the halving fell far
    further than the hours before it, stood out, and alerted: a false alert
    a week after any one-hour spike. Measured against the hour's
    typical partner, it moved as far as they did, and folds."""
    step_hour = 24 * 22
    head = step_hour + hours_in
    rng = random.Random(1)
    rates = [
        5 * _quiet_night_busy_day(hour) * (0.5 if hour >= step_hour else 1.0)
        for hour in range(head + 30)
    ]
    rates[head - 168] *= 3.0
    counts = _counts_around(rng, rates)
    assert _held_a_one_off_at(counts, head, rising=False)[0]

    for age in (3, 4, 5, 10, 12):
        rows, verdicts = _production_scan(counts, head + age)
        assert verdicts.get(head, True) is True, age
        assert head not in rows, age


def test_the_standout_after_a_one_hour_outage_leaves_the_outage_out() -> None:
    """Twelve hours into a doubling, the hour's partner a week before was a
    one-hour outage. Against that outage, an ordinary hour of the doubling
    moves far further than the hours before it and clears the gate by far.
    Against the partner an unsized bucket is measured against
    (``_standout_partner``), the hour's typical level, it moves as they do."""
    rng = random.Random(7)
    counts = [float(200 + rng.randint(-20, 20)) for _ in range(1_000)]
    head = len(counts) - 1
    for hour in range(head - 12, head + 1):
        counts[hour] *= 2
    counts[head - 168] = 0.0
    assert _held_a_one_off_at(counts, head, rising=True)[0]
    typical = anomaly_detector._standout_partner(
        counts[head - 168], (counts[head - 336], counts[head - 504]), rising=True
    )

    def standout(partner: float | None) -> float | None:
        return _standout_at_head(
            counts,
            interval=timedelta(hours=1),
            period=168,
            loaded_from=0,
            history=anomaly_detector._MIN_PHASE_CYCLES * 168,
            partner=partner,
        )

    raw, measured = standout(None), standout(typical)
    assert raw is not None and raw > anomaly_detector._STANDOUT_MIN_SPREAD
    assert measured is not None and measured < anomaly_detector._STANDOUT_MIN_SPREAD


def test_a_burst_on_a_noisy_series_whose_earlier_week_ran_high_keeps_its_row() -> None:
    """A series whose same hour wanders by about 50% from day to day burst to
    12 times its level for an hour. Its partner a week before was an
    ordinary hour, but the same hour two weeks before had run 60% high, so
    the partner reads as having held a one-off and the bucket has no size.
    Measured against that high week, the furthest of the three, the burst's
    lift lost the whole of that noise and fell under the gate (about 4.1
    against 4.5), and its row folded. The median of the three is the
    ordinary partner, and the burst keeps its row in every scan."""
    head = _BURST_HOUR
    rng = random.Random(1)
    level = 5 * _quiet_night_busy_day(head)
    rates = [5 * _quiet_night_busy_day(hour) * exp(rng.gauss(0, 0.5)) for hour in range(head + 12)]
    rates[head] = 12 * level
    counts = _counts_around(rng, rates)
    counts[head - 168] = float(round(level))
    counts[head - 336] = float(round(level * 1.6))
    counts[head - 504] = float(round(level * 1.1))
    held, typical = _held_a_one_off_at(counts, head, rising=True)
    assert held
    against_typical = _standout_at_head(
        counts[: head + 1],
        interval=timedelta(hours=1),
        period=168,
        loaded_from=0,
        history=anomaly_detector._MIN_PHASE_CYCLES * 168,
        partner=typical,
    )
    assert against_typical is not None
    assert against_typical < anomaly_detector._STANDOUT_MIN_SPREAD

    for age in (3, 4, 5, 10):
        assert _kept_in_its_run(counts, head, age=age), age


def test_an_unsized_hour_whose_partner_ran_high_does_not_stand_out() -> None:
    """A series of about 200 an hour halved twelve hours ago. The hour's
    partner a week before ran high, at 258, just inside its counting noise
    of the same hour in the two weeks before (200), so it held no one-off;
    the hour itself came in a sigma low, at 90. Against that partner, the
    ordinary hour of the halving fell further than the hours before it, by
    more than the gate, and an unsized bucket kept its row. Measured
    against the median of the three weeks, it moved as they did."""
    rng = random.Random(3)
    counts = [float(round(rng.gauss(200, sqrt(200)))) for _ in range(1_000)]
    head = len(counts) - 1
    for hour in range(head - 12, head + 1):
        counts[hour] = float(round(counts[hour] / 2))
    counts[head] = 90.0
    counts[head - 168], counts[head - 336], counts[head - 504] = 258.0, 200.0, 200.0
    assert not _held_a_one_off_at(counts, head, rising=False)[0]
    partner = anomaly_detector._standout_partner(258.0, (200.0, 200.0), rising=False)

    def standout(partner: float | None) -> float | None:
        return _standout_at_head(
            counts,
            interval=timedelta(hours=1),
            period=168,
            loaded_from=0,
            history=anomaly_detector._MIN_PHASE_CYCLES * 168,
            partner=partner,
            rising=False,
        )

    raw, measured = standout(None), standout(partner)
    assert raw is not None and raw > anomaly_detector._STANDOUT_MIN_SPREAD
    assert measured is not None and measured < anomaly_detector._STANDOUT_MIN_SPREAD


def test_the_standout_partner_drops_the_odd_week_out() -> None:
    """The partner a one-off sat on drops out, and so does a noisy earlier
    week; the result never moves against the run's way, and with one
    earlier week only it is the typical partner."""
    standout_partner = anomaly_detector._standout_partner
    assert standout_partner(0.0, (200.0, 210.0), rising=True) == 200.0
    assert standout_partner(600.0, (200.0, 190.0), rising=False) == 200.0
    assert standout_partner(100.0, (160.0, 105.0), rising=True) == 105.0
    assert standout_partner(100.0, (60.0, 120.0), rising=True) == 100.0
    assert standout_partner(100.0, (160.0,), rising=True) == 160.0


def test_a_signed_series_sizes_no_bucket_of_its_run() -> None:
    """Neither shape of a size means anything across zero, so a signed
    series' run sizes no bucket, not even an unsized one, and every
    same-way row folds into it, as before: the burst that keeps its row on
    a count series is that run's on a signed one."""
    head = _BURST_HOUR
    counts = _wandering_burst_counts()
    end = head + 3
    points = [
        SeriesPoint(bucket=_bucket(hour), count=counts[hour]) for hour in range(end - 534, end)
    ]
    expanded = expand_series(points, interval=timedelta(hours=1), end_exclusive=_bucket(end))
    components = _fit_components([point.count for point in expanded], interval=timedelta(hours=1))
    assert components is not None

    def run(*, signed: bool) -> Any:
        return _detect_trend_shift(
            expanded,
            components,
            evaluation_start=_bucket(end - 30),
            settings=PRODUCTION_SETTINGS,
            interval=timedelta(hours=1),
            signed=signed,
        )

    counted, signed = run(signed=False), run(signed=True)
    assert isinstance(counted.shift_sizes.get(_bucket(head)), anomaly_detector.Unsized)
    assert _bucket(head) in signed.shifted_buckets
    assert signed.shift_sizes == {}
