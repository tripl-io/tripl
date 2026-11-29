"""A sparse, bursty count series is not flagged for what its own history calls ordinary.

The shape comes from a real case: an event fired on every step of a slider, by
a handful of devices an hour, each sending hundreds of rows within seconds. By
the hour the series is either empty or a burst of hundreds, and the
hour-of-week baseline turned its empty hours into "0 vs 520, down 100%" drops
and its bursts into spikes every day.

The fixtures are simulated over five weeks of hourly buckets with a fixed seed:
the bursty series next to a dense one of similar volume. Covers the detector
(``detect_anomalies``), the classification itself (``sparse_profile``), the
per-row decision (``_spare_ordinary_sparse_points``), and the reason travelling
through the stored baseline to the chart payload.
"""

from __future__ import annotations

import math
import random
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.analyzers._sparse_series import (
    SPARSE_LOW,
    USUAL_BURST,
    SparseProfile,
    sparse_profile,
)
from tripl.core.analyzers.anomaly_detector import (
    AnomalyDetectionSettings,
    BaselinePoint,
    DetectedAnomaly,
    DetectionResult,
    SeriesPoint,
    _grid_slots,
    _spare_ordinary_sparse_points,
    detect_anomalies,
)
from tripl.models import Base
from tripl.models.metric_baseline import MetricBaseline
from tripl.services.metrics_service import _build_metric_points
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_metric_baseline_band import _point_at, _seed_route_scope, _seed_scope
from tripl.worker.tasks.metrics import detect as metrics_detect

_HOUR = timedelta(hours=1)
_START = datetime(2026, 6, 1, tzinfo=UTC)
_WEEK = 24 * 7
_LENGTH = 5 * _WEEK
# The project defaults: sigma 4, an expectation of at least 50 to be scored.
_SETTINGS = AnomalyDetectionSettings(
    baseline_window_buckets=14,
    min_history_buckets=7,
    sigma_threshold=4.0,
    min_expected_count=50,
)


def _daily_shape(index: int) -> float:
    """0.2 in the small hours up to 1.0 in the afternoon."""
    return 0.6 - 0.4 * math.cos(2 * math.pi * ((index % 24) - 3) / 24)


def _poisson(rng: random.Random, rate: float) -> int:
    limit, count, product = math.exp(-rate), 0, rng.random()
    while product >= limit:
        count += 1
        product *= rng.random()
    return count


def _bursty_counts(seed: int = 0) -> list[int]:
    """0-7 devices an hour, each sending a burst of about 85 rows (up to 1,300)."""
    rng = random.Random(seed)
    counts = []
    for index in range(_LENGTH):
        devices = _poisson(rng, 3.0 * _daily_shape(index))
        counts.append(
            sum(min(1300, int(rng.lognormvariate(math.log(85), 1.0))) for _ in range(devices))
        )
    return counts


def _dense_counts(seed: int = 0) -> list[int]:
    """The same daily shape at about 500 an hour, never empty."""
    rng = random.Random(seed)
    return [
        max(0, round(rng.gauss(500 * _daily_shape(index), math.sqrt(500 * _daily_shape(index)))))
        for index in range(_LENGTH)
    ]


def _detect(counts: list[int], *, window: int = _WEEK) -> DetectionResult:
    points = [SeriesPoint(bucket=_START + _HOUR * i, count=c) for i, c in enumerate(counts)]
    end = _START + _HOUR * len(counts)
    return detect_anomalies(
        points,
        interval=_HOUR,
        evaluation_start=end - _HOUR * window,
        evaluation_end=end,
        settings=_SETTINGS,
    )


def _profile(counts: list[int], cut: int | None = None) -> SparseProfile | None:
    points = [SeriesPoint(bucket=_START + _HOUR * i, count=c) for i, c in enumerate(counts)]
    slots = _grid_slots(points, _HOUR)
    return sparse_profile(
        [float(c) for c in counts],
        slots,
        cut=len(counts) if cut is None else cut,
        period=_WEEK,
        busy_floor=_SETTINGS.min_expected_count,
    )


def _reasons(result: DetectionResult) -> dict[datetime, str]:
    return {
        baseline.bucket: baseline.unflagged_reason
        for baseline in result.baselines
        if baseline.unflagged_reason is not None
    }


# --------------------------------------------------------------------------- #
# The real shape: a week of a 0-or-burst series next to a dense one
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_a_bursty_series_no_longer_flags_its_ordinary_empty_hours_and_bursts(seed: int) -> None:
    counts = _bursty_counts(seed)
    # The fixture is the shape of the real case: empty in about a quarter of
    # its hours, bursts of hundreds and more otherwise.
    assert 0.15 < sum(1 for count in counts if count == 0) / len(counts) < 0.35
    assert max(counts) > 1000

    result = _detect(counts)

    # Before the change this week carried 16-22 rows ("0 vs 530", "1208 vs
    # 418"...). Now nothing that the series' own history calls ordinary.
    assert len(result.anomalies) <= 1
    assert all(anomaly.actual_count > 0 for anomaly in result.anomalies)
    # Every row it dropped says why, on the baseline the chart draws.
    reasons = _reasons(result)
    assert len(reasons) >= 15
    assert set(reasons.values()) == {SPARSE_LOW, USUAL_BURST}
    assert any(counts[(bucket - _START) // _HOUR] == 0 for bucket in reasons)


def test_the_dense_neighbour_is_untouched_and_still_alerts_when_it_falls_to_zero() -> None:
    counts = _dense_counts()
    assert _profile(counts) is None
    assert _detect(counts).anomalies == []

    outage = counts[:-6] + [0] * 6
    result = _detect(outage)

    # One drop, at the first empty hour, and no bucket excused.
    first_empty = _START + _HOUR * (_LENGTH - 6)
    assert [(a.bucket, a.direction, a.actual_count) for a in result.anomalies] == [
        (first_empty, "drop", 0.0)
    ]
    assert _reasons(result) == {}


def test_a_dense_series_that_only_recently_started_dropping_out_alerts_at_the_start() -> None:
    counts = _dense_counts(seed=4)
    rng = random.Random(9)
    # The last three days lose about a third of their hours: a real, intermittent
    # outage, which makes the recent history look sparse.
    flapping = [
        0 if index >= _LENGTH - 72 and rng.random() < 0.3 else count
        for index, count in enumerate(counts)
    ]
    first_empty = next(i for i in range(_LENGTH - 72, _LENGTH) if flapping[i] == 0)

    result = _detect(flapping)

    drops = [a for a in result.anomalies if a.direction == "drop"]
    assert drops and drops[0].bucket == _START + _HOUR * first_empty
    assert drops[0].actual_count == 0.0
    # The older half of the history is dense, so the series is not sparse and
    # nothing is excused.
    assert _reasons(result) == {}


def test_a_burst_far_larger_than_usual_is_still_a_spike() -> None:
    counts = _bursty_counts(seed=1)
    # The last day sends six times as many rows per hour: a re-sending client.
    flooded = counts[:-24] + [count * 6 for count in counts[-24:]]

    result = _detect(flooded, window=24)

    spikes = [a for a in result.anomalies if a.direction == "spike"]
    assert spikes
    usual = _profile(counts, cut=_LENGTH - 24)
    assert usual is not None
    assert all(a.actual_count > usual.largest_usual_burst for a in spikes)


# Production loads three weeks of history before the window it scores.
_PRODUCTION_HISTORY = 3 * _WEEK


def _with_hourly_dropouts(counts: list[int], share: float, seed: int = 7) -> list[int]:
    """A dense series that drops out for single busy hours now and then."""
    rng = random.Random(seed)
    return [
        0 if index % 24 >= 6 and rng.random() < share else count
        for index, count in enumerate(counts)
    ]


@pytest.mark.parametrize("share", [0.06, 0.08])
def test_a_dense_series_with_chronic_dropouts_still_reports_a_fall_and_a_night_spike(
    share: float,
) -> None:
    # About one or two empty busy hours a day, every day: often enough to
    # clear the empty-run rate, but every hour it does send is at its usual
    # level, so it is not a bursty series.
    counts = _with_hourly_dropouts(_dense_counts()[: _PRODUCTION_HISTORY + 48], share)
    history = counts[:_PRODUCTION_HISTORY]
    assert sum(1 for count in history if count == 0) / (len(history) / 24) > 1.0
    assert _profile(history) is None

    for factor in (2, 10):
        # The last ten hours fall to a half, then a tenth, of their level.
        fallen = counts[:-10] + [count // factor for count in counts[-10:]]
        result = _detect(fallen, window=10)
        drops = [a for a in result.anomalies if a.direction == "drop" and a.actual_count > 0]
        fall_start = _START + _HOUR * (len(fallen) - 10)
        assert drops and drops[0].bucket <= fall_start + _HOUR
        assert _reasons(result) == {}

    # Three night hours at three times their level, still under the daytime
    # peak: unusual for the hour, ordinary for the series as a whole.
    night = list(counts)
    night_hours = [
        i for i in range(len(night) - 24, len(night)) if 1 <= i % 24 <= 3 and night[i] > 0
    ]
    assert night_hours
    for index in night_hours:
        night[index] *= 3
    assert all(night[i] < max(history) for i in night_hours)
    result = _detect(night, window=24)
    spikes = {a.bucket for a in result.anomalies if a.direction == "spike"}
    assert {_START + _HOUR * i for i in night_hours} <= spikes
    assert _reasons(result) == {}


@pytest.mark.parametrize("seed", [0, 3])
def test_a_bursty_series_that_dies_to_a_trickle_still_alerts(seed: int) -> None:
    # Three weeks of the bursty series, then three days of one row an hour: a
    # stuck device, or a release that fires the event once instead of per step.
    counts = _bursty_counts(seed)[: _PRODUCTION_HISTORY + 72]
    trickle = counts[:-72] + [1] * 72

    result = _detect(trickle, window=72)

    drops = [a for a in result.anomalies if a.direction == "drop"]
    assert drops
    assert all(a.actual_count == 1.0 for a in drops)
    # One row an hour is below anything the series sends when it sends at all.
    profile = _profile(trickle, cut=_PRODUCTION_HISTORY)
    assert profile is not None and profile.is_empty(1.0)


# --------------------------------------------------------------------------- #
# The classification
# --------------------------------------------------------------------------- #


def test_the_bursty_fixture_is_sparse_with_short_empty_runs_and_known_burst_sizes() -> None:
    profile = _profile(_bursty_counts())

    assert profile is not None
    assert 1 <= profile.longest_usual_empty_run <= 6
    assert 500 < profile.largest_usual_burst < 2500


def test_past_outages_on_a_dense_series_do_not_make_it_sparse() -> None:
    counts = _dense_counts(seed=3)
    # Four separate outages over the five weeks, a few hours each.
    for start in (100, 300, 500, 700):
        counts[start : start + 4] = [0] * 4

    assert _profile(counts) is None


def test_a_business_hours_series_is_not_sparse() -> None:
    rng = random.Random(5)
    counts = [
        _poisson(rng, 200) if (index // 24) % 7 < 5 and 9 <= index % 24 < 18 else 0
        for index in range(_LENGTH)
    ]
    # Empty every night and every weekend, but never at a weekday working hour.
    assert _profile(counts) is None

    # So a weekday morning that stays empty is still an outage.
    outage_start = max(i for i in range(_LENGTH - 30) if (i // 24) % 7 < 5 and i % 24 == 9)
    result = _detect(counts[:outage_start] + [0] * (_LENGTH - outage_start))
    assert any(
        a.bucket == _START + _HOUR * outage_start and a.direction == "drop"
        for a in result.anomalies
    )


def test_a_series_must_be_sparse_in_both_halves_of_its_history() -> None:
    bursty = _bursty_counts()
    dense = _dense_counts()
    half = _LENGTH // 2

    assert _profile(bursty) is not None
    assert _profile(dense[:half] + bursty[half:]) is None
    assert _profile(bursty[:half] + dense[half:]) is None


# --------------------------------------------------------------------------- #
# The per-row decision
# --------------------------------------------------------------------------- #


def _row(index: int, actual: float, direction: str) -> DetectedAnomaly:
    return DetectedAnomaly(
        bucket=_START + _HOUR * index,
        actual_count=actual,
        expected_count=400.0,
        stddev=20.0,
        z_score=-20.0 if direction == "drop" else 20.0,
        direction=direction,
        effective_stddev=20.0,
    )


def _decide(
    counts: list[int], rows: list[DetectedAnomaly]
) -> tuple[list[DetectedAnomaly], dict[datetime, str]]:
    points = [SeriesPoint(bucket=_START + _HOUR * i, count=c) for i, c in enumerate(counts)]
    return _spare_ordinary_sparse_points(
        rows,
        [float(c) for c in counts],
        _grid_slots(points, _HOUR),
        index_by_bucket={point.bucket: index for index, point in enumerate(points)},
        interval=_HOUR,
        settings=_SETTINGS,
    )


def test_an_empty_run_longer_than_usual_is_flagged_once_it_outgrows_the_usual() -> None:
    counts = _bursty_counts()
    profile = _profile(counts)
    assert profile is not None
    usual = profile.longest_usual_empty_run
    # The series dies: busy afternoon hours stay empty for a whole day.
    death = _LENGTH - 24
    dead = counts[:death] + [0] * 24
    busy_hours = [index for index in range(death, _LENGTH) if index % _WEEK in profile.busy_phases]
    rows = [_row(index, 0.0, "drop") for index in busy_hours]

    kept, reasons = _decide(dead, rows)

    # The first ``usual`` busy hours are what the series does anyway; the next
    # one is longer than any ordinary empty run, and from there on it alerts.
    assert [r.bucket for r in kept] == [_START + _HOUR * i for i in busy_hours[usual:]]
    assert set(reasons) == {_START + _HOUR * i for i in busy_hours[:usual]}
    assert set(reasons.values()) == {SPARSE_LOW}


def test_a_trickle_is_judged_by_the_empty_run_rule() -> None:
    counts = _bursty_counts()
    profile = _profile(counts)
    assert profile is not None
    usual = profile.longest_usual_empty_run
    death = _LENGTH - 24
    trickle = counts[:death] + [1] * 24
    busy_hours = [index for index in range(death, _LENGTH) if index % _WEEK in profile.busy_phases]
    rows = [_row(index, 1.0, "drop") for index in busy_hours]

    kept, reasons = _decide(trickle, rows)

    # Exactly like an empty run: the first ``usual`` busy hours are ordinary,
    # the rest alert.
    assert [r.bucket for r in kept] == [_START + _HOUR * i for i in busy_hours[usual:]]
    assert set(reasons) == {_START + _HOUR * i for i in busy_hours[:usual]}


def test_low_non_empty_buckets_and_usual_bursts_are_ordinary_but_not_on_a_dense_series() -> None:
    bursty = _bursty_counts()
    dense = _dense_counts()
    low = next(i for i in range(_LENGTH - _WEEK, _LENGTH) if 0 < bursty[i] < 50)
    burst = next(i for i in range(_LENGTH - _WEEK, _LENGTH) if 300 < bursty[i] < 600)
    rows = [_row(low, float(bursty[low]), "drop"), _row(burst, float(bursty[burst]), "spike")]

    kept, reasons = _decide(bursty, rows)
    assert kept == []
    assert reasons == {
        _START + _HOUR * low: SPARSE_LOW,
        _START + _HOUR * burst: USUAL_BURST,
    }

    dense_rows = [_row(low, 10.0, "drop"), _row(burst, 900.0, "spike")]
    assert _decide(dense, dense_rows) == (dense_rows, {})


# --------------------------------------------------------------------------- #
# The reason travels to the chart
# --------------------------------------------------------------------------- #


@pytest.fixture
def sync_session_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'sparse_series.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
        Base.metadata.drop_all(engine)
    finally:
        engine.dispose()


def test_the_worker_stores_the_reason_with_the_baseline(
    sync_session_factory: sessionmaker[Session],
) -> None:
    bucket = datetime(2026, 6, 1, 10, tzinfo=UTC)
    with sync_session_factory() as session:
        config, event_type = _seed_scope(session)
        for reason in (SPARSE_LOW, None):
            metrics_detect._replace_scope_baselines(
                session,
                scan_config_id=config.id,
                scope_type="event_type",
                scope_ref=str(event_type.id),
                evaluation_start=bucket,
                evaluation_end=bucket + _HOUR,
                baselines=[
                    BaselinePoint(
                        bucket=bucket,
                        expected_count=520.0,
                        effective_stddev=26.0,
                        unflagged_reason=reason,
                    )
                ],
            )
            session.commit()
            row = session.execute(
                select(MetricBaseline).where(MetricBaseline.scan_config_id == config.id)
            ).scalar_one()
            # A rescore that no longer excuses the bucket clears the reason.
            assert row.unflagged_reason == reason


def test_points_carry_the_reason_only_where_one_was_stored() -> None:
    excused, plain = _START, _START + _HOUR
    points = _build_metric_points(
        interval="1h",
        metric_rows=[(excused, 0), (plain, 480)],
        anomalies=[],
        baselines={excused: (520.0, 26.0, SPARSE_LOW), plain: (500.0, 25.0, None)},
    )

    assert points[0].unflagged_reason == SPARSE_LOW
    assert points[1].unflagged_reason is None
    dumped = [point.model_dump(mode="json") for point in points]
    assert dumped[0]["unflagged_reason"] == SPARSE_LOW
    assert "unflagged_reason" not in dumped[1]


def test_an_unknown_stored_reason_is_not_served() -> None:
    points = _build_metric_points(
        interval="1h",
        metric_rows=[(_START, 0)],
        anomalies=[],
        baselines={_START: (520.0, 26.0, "from_a_newer_build")},
    )

    assert points[0].unflagged_reason is None


@pytest.mark.asyncio
async def test_the_event_route_serves_the_stored_reason(client: AsyncClient) -> None:
    scope = await _seed_route_scope(client, "sparse-reason")
    config_id, event_id = scope["config_id"], scope["event_id"]
    scored = scope["scored"]
    assert isinstance(config_id, uuid.UUID) and isinstance(scored, datetime)
    async with TestSessionLocal() as session:
        session.add(
            MetricBaseline(
                id=uuid.uuid4(),
                scan_config_id=config_id,
                scope_type="event",
                scope_ref=str(event_id),
                bucket=scored,
                expected_count=520.0,
                effective_stddev=26.0,
                unflagged_reason=USUAL_BURST,
            )
        )
        await session.commit()

    resp = await client.get(f"/api/v1/projects/{scope['slug']}/events/{event_id}/metrics")

    assert resp.status_code == 200, resp.text
    assert _point_at(resp.json()["data"], scored)["unflagged_reason"] == USUAL_BURST
