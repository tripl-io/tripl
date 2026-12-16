from datetime import UTC, datetime, timedelta

import pytest

from tripl.alert_confirmation import HOUR, NEXT_HOUR, UNCONFIRMED, notification_timings
from tripl.core.analyzers.anomaly_detector import (
    AnomalyDetectionSettings,
    BaselinePoint,
    DetectedAnomaly,
    DetectionResult,
    SeriesPoint,
)

T = datetime(2026, 8, 24, tzinfo=UTC)
SETTINGS = AnomalyDetectionSettings(48, 24, 4, 10)


def _score(
    *,
    actual: float = 120,
    previous: float = 100,
    following: float = 100,
    kind: str = "phase",
    settled: bool = True,
    noisy: bool = True,
    weeks: int = 3,
    interval: timedelta = HOUR,
    also_flagged: bool = False,
) -> dict[datetime, str]:
    # Changes alternate sign across matched weeks, with a quiet baseline at T.
    points = [
        SeriesPoint(T - i * HOUR, (60 if i % 2 else 140) if noisy and (i // 168) % 2 else 100)
        for i in range(weeks * 168, 1, -1)
    ]
    points.extend(
        [SeriesPoint(T - HOUR, previous), SeriesPoint(T, actual), SeriesPoint(T + HOUR, following)]
    )
    bands = tuple(BaselinePoint(T + i * HOUR, 100, 5) for i in range(-1, 2 if settled else 1))
    rows = [
        DetectedAnomaly(
            T, actual, 100, 5, (actual - 100) / 5, "spike" if actual > 100 else "drop", 5, kind
        )
    ]
    if also_flagged:
        rows.append(DetectedAnomaly(T + HOUR, following, 100, 5, 4, "spike", 5))
    return notification_timings(
        points, DetectionResult(anomalies=rows, baselines=bands), interval, SETTINGS
    )


@pytest.mark.parametrize("sign", [-1, 1])
def test_only_adjacent_settled_same_direction_support_counts(sign: int) -> None:
    actual = 100 + sign * 20
    support = 100 + sign * 10
    assert _score(actual=actual) == {T: UNCONFIRMED}
    assert _score(actual=actual, previous=support) == {}
    assert _score(actual=actual, following=support) == {T: NEXT_HOUR}
    assert _score(actual=actual, following=200 - support) == {T: UNCONFIRMED}
    assert _score(actual=actual, following=support, settled=False) == {T: UNCONFIRMED}
    assert _score(actual=actual, following=100 + sign * 9) == {T: UNCONFIRMED}


def test_strong_short_history_quiet_and_other_paths_stay_immediate() -> None:
    for actual in (0, 50, 150):
        assert _score(actual=actual) == {}
    for kind in ("trend", "rolling", "fractional"):
        assert _score(kind=kind) == {}
    assert _score(interval=timedelta(days=1)) == {}
    assert _score(weeks=2) == {}
    assert _score(noisy=False) == {}
    assert _score(following=120, also_flagged=True) == {T: UNCONFIRMED}


def test_real_phase_recalculation_waits_for_settled_neighbour() -> None:
    import random

    from tripl.core.analyzers.anomaly_detector import detect_anomalies

    rng = random.Random(44)
    points = [
        SeriesPoint(T - i * HOUR, 1000 if i % 168 in (0, 1, 167) else rng.randint(500, 1500))
        for i in range(540, 0, -1)
    ]
    points.extend([SeriesPoint(T, 1350), SeriesPoint(T + HOUR, 1220)])
    for settling, expected in [(1, UNCONFIRMED), (0, NEXT_HOUR)]:
        result = detect_anomalies(
            points,
            interval=HOUR,
            evaluation_start=T - HOUR,
            evaluation_end=T + 2 * HOUR,
            settings=SETTINGS,
            settling_buckets=settling,
        )
        assert [row.bucket for row in result.anomalies] == [T]
        assert notification_timings(points, result, HOUR, SETTINGS) == {T: expected}
