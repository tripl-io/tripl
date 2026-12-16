from datetime import UTC, datetime, timedelta

from tripl.core.analyzers.anomaly_detector import (
    AnomalyDetectionSettings,
    SeriesPoint,
    _small_count_drop,
    detect_anomalies,
)

START = datetime(2026, 1, 1, tzinfo=UTC)
HOUR = timedelta(hours=1)
CFG = AnomalyDetectionSettings(14, 7, 4.0, 0)


def series(xs: list[float]) -> list[SeriesPoint]:
    return [SeriesPoint(START + i * HOUR, x) for i, x in enumerate(xs)]


def test_sustained_partial_loss_and_settling() -> None:
    points = series([12.0] * 360 + [6.0] * 12)
    for end, expected in [(367, []), (368, [365]), (372, [365])]:
        result = detect_anomalies(
            points[:end],
            interval=HOUR,
            evaluation_start=START + 350 * HOUR,
            evaluation_end=START + end * HOUR,
            settings=CFG,
            settling_buckets=2,
        )
        drops = [a for a in result.anomalies if a.direction == "drop"]
        assert [a.bucket for a in drops] == [START + i * HOUR for i in expected]
        for a in drops:
            assert a.actual_count == 6 and a.expected_count == 12
            assert a.kind == "trend" and a.z_score <= -4
    shifted = detect_anomalies(
        points,
        interval=HOUR,
        evaluation_start=START + 366 * HOUR,
        evaluation_end=START + 372 * HOUR,
        settings=CFG,
        settling_buckets=2,
    )
    assert not shifted.anomalies


def test_partial_loss_guards() -> None:
    xs = [12.0] * 360 + [5.0] * 6
    points = series(xs)
    idx = len(xs) - 1
    slots = list(range(len(xs)))
    assert _small_count_drop(points, xs, slots, idx, CFG)
    for limit in [13, 50]:
        assert (
            _small_count_drop(points, xs, slots, idx, AnomalyDetectionSettings(14, 7, 4.0, limit))
            is None
        )
    assert (
        _small_count_drop(points, xs, slots, idx, AnomalyDetectionSettings(14, 7, 8.0, 0)) is None
    )
    assert _small_count_drop(points, xs, [*slots[:-1], idx + 1], idx, CFG) is None
    assert _small_count_drop(points, xs, slots, 340, CFG) is None
    for tail in ([12.0] * 5 + [1.0], [5.0] * 5 + [15.0], [0.0] * 6, [0.0, 1.0, 1.0, 1.0, 1.0, 1.0]):
        sample = xs[:-6] + tail
        assert _small_count_drop(series(sample), sample, slots, idx, CFG) is None


def test_normal_weekly_low_and_prior_level_change_are_not_new_drops() -> None:
    xs = [12.0] * 360 + [4.0] * 6
    slots = range(len(xs))
    for lag in (168, 336):
        xs[360 - lag : 366 - lag] = [4.0] * 6
    assert _small_count_drop(series(xs), xs, slots, 365, CFG) is None
    xs = [12.0] * 336 + [4.0] * 30
    assert _small_count_drop(series(xs), xs, slots, 365, CFG) is None
    xs = [100.0] * 360 + [5.0] * 6
    assert _small_count_drop(series(xs), xs, slots, 365, CFG) is None
