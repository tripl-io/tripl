from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from tripl.core.analyzers.anomaly_detector import (
    AnomalyDetectionSettings,
    SeriesPoint,
    _silent_run_baseline,
    detect_anomalies,
)

HOUR = timedelta(hours=1)
START = datetime(2026, 1, 1, tzinfo=UTC)
SETTINGS = AnomalyDetectionSettings(14, 7, 4.0, 0)


def test_two_small_hours_are_one_outage_after_settling() -> None:
    points = [SeriesPoint(START + i * HOUR, 10 if i < 180 else 0) for i in range(188)]
    for size in (183, 184, 188):
        result = detect_anomalies(
            points[:size],
            interval=HOUR,
            evaluation_start=points[175].bucket,
            evaluation_end=START + size * HOUR,
            settings=SETTINGS,
            settling_buckets=2,
        )
        if size == 183:
            assert not result.anomalies
            continue
        assert [a.bucket for a in result.anomalies] == [points[181].bucket]
        a = result.anomalies[0]
        assert a.z_score == pytest.approx(-(20**0.5))
        assert a.actual_count == 0 and a.direction == "drop"
        b = next(b for b in result.baselines if b.bucket == a.bucket)
        assert b.expected_count == a.expected_count
        assert b.effective_stddev == a.effective_stddev


def test_silence_respects_history_coverage_and_recurring_pauses() -> None:
    values = [10.0] * 180 + [0.0, 0.0]
    slots = list(range(len(values)))
    assert _silent_run_baseline(values, slots, 181, SETTINGS)
    for start in [12, 156, 177]:
        paused = values.copy()
        paused[start : start + 2] = [0.0, 0.0]
        assert _silent_run_baseline(paused, slots, 181, SETTINGS) is None
    assert _silent_run_baseline(values, [*slots[:-1], 182], 181, SETTINGS) is None
    assert (
        _silent_run_baseline(values, slots, 181, AnomalyDetectionSettings(14, 7, 4.0, 11)) is None
    )
    assert _silent_run_baseline(values[13:], slots[13:], 168, SETTINGS) is None


@pytest.mark.parametrize(("interval", "fill"), [(HOUR, False), (HOUR * 6, True), (HOUR / 4, True)])
def test_run_evidence_only_for_hourly_counts(interval: timedelta, fill: bool) -> None:
    # For fractional metrics a zero can be a valid measured value.
    points = [SeriesPoint(START + i * interval, 2 if i < 180 else 0) for i in range(186)]
    with patch("tripl.core.analyzers.anomaly_detector._silent_run_baseline") as run:
        result = detect_anomalies(
            points,
            interval=interval,
            evaluation_start=points[180].bucket,
            evaluation_end=START + 186 * interval,
            settings=AnomalyDetectionSettings(14, 7, 30.0, 0),
            fill_gaps=fill,
        )
    assert not result.anomalies
    run.assert_not_called()


def test_silence_evidence_is_causal_and_does_not_override_sigma() -> None:
    values = [4.0] * 180 + [0.0] * 6
    slots = list(range(len(values)))
    for i in range(181, 186):
        full = _silent_run_baseline(values, slots, i, SETTINGS)
        prefix = _silent_run_baseline(values[: i + 1], slots[: i + 1], i, SETTINGS)
        assert full == prefix
        assert full is not None
        assert full.expected_count / full.effective_stddev == pytest.approx((4 * (i - 179)) ** 0.5)
    points = [SeriesPoint(START + i * HOUR, count) for i, count in enumerate(values)]

    def scan(sigma: float) -> list[datetime]:
        result = detect_anomalies(
            points,
            interval=HOUR,
            evaluation_start=points[180].bucket,
            evaluation_end=START + len(values) * HOUR,
            settings=AnomalyDetectionSettings(14, 7, sigma, 0),
        )
        return [a.bucket for a in result.anomalies if a.kind != "trend"]

    assert scan(4.0) == [points[183].bucket]
    assert scan(5.0) == []
