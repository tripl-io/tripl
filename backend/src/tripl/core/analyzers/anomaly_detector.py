from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import cache, lru_cache, partial
from math import ceil, isfinite, log, sqrt
from statistics import fmean, median
from typing import NamedTuple

import numpy as np
from statsmodels.tsa.seasonal import MSTL, STL

from tripl.core.analyzers._sparse_series import (
    SPARSE_LOW,
    USUAL_BURST,
    SparseProfile,
    sparse_profile,
)
from tripl.models.domain_enums import MetricScopeType

SCOPE_PROJECT_TOTAL = MetricScopeType.project_total.value
SCOPE_EVENT_TYPE = MetricScopeType.event_type.value
SCOPE_EVENT = MetricScopeType.event.value
SCOPE_METRIC = MetricScopeType.metric.value
# Seasonal periods (in buckets) used by the STL/MSTL decomposition for the
# trend-shift detector and the forecast. Ascending order matters: MSTL drops
# periods longer than half the series and keeps the shortest survivors first.
_SEASONAL_PERIODS_BY_INTERVAL_SECONDS: dict[int, tuple[int, ...]] = {
    15 * 60: (96, 96 * 7),
    60 * 60: (24, 24 * 7),
    6 * 60 * 60: (4, 4 * 7),
    24 * 60 * 60: (7,),
}
_MIN_CYCLES_PER_PERIOD = 2
# Phase (seasonal) baseline periods in descending length order. Each bucket is
# compared against the same position in the longest cycle with enough history
# (hour-of-week, then hour-of-day) so recurring seasonal troughs match past
# troughs instead of firing phase-locked false positives.
_PHASE_PERIODS_BY_INTERVAL_SECONDS: dict[int, tuple[int, ...]] = {
    15 * 60: (96 * 7, 96),
    60 * 60: (24 * 7, 24),
    6 * 60 * 60: (4 * 7, 4),
    24 * 60 * 60: (7,),
}
# Minimum number of complete same-phase cycles required before a phase period is
# usable. Below this we fall back to the next-shorter period, then to the plain
# rolling baseline (for brand-new series).
_MIN_PHASE_CYCLES = 3
# Lower bound on stddev relative to expected magnitude. Without it a perfectly
# stable series (stddev=0) treats any micro-deviation as a multi-sigma event —
# e.g. baseline=1000±0, current=1010 would score z=10. A 3% floor anchors the
# z-scale to "noticeable change relative to volume" instead of pure 1.0-units.
_RELATIVE_STDDEV_FLOOR_RATIO = 0.03
# Per-bucket phase baseline is noisier (single point vs a cycle median), so it
# uses a wider relative floor than the rolling baseline.
_PHASE_STDDEV_FLOOR_RATIO = 0.05
# Stddev floor for deseasonalized trend shifts, matching the 0.05 phase floor
# so tight residuals do not inflate small level wobble into multi-sigma shifts.
# Paired with ``_TREND_MIN_RELATIVE_SHIFT`` to enforce a visible effect size.
_TREND_STDDEV_FLOOR_RATIO = 0.05
# Minimum fractional level change (relative to max of pre-shift and current
# levels) ANDed with sigma so minor sinusoidal wobble under 15% does not alert.
_TREND_MIN_RELATIVE_SHIFT = 0.15
# Max noise-normalized scatter for a raw level shift shape (``_raw_level_shift``).
# Clean steps sit below 1; misfits (such as a seasonal launch read as a flat
# addition) scatter much higher and would widen bands past real spikes if used.
_SHAPE_FIT_MAX_SCATTER = 3.0
# Days back to read a bucket's own hour for ``PhaseShift``: 3 consecutive days
# always include a weekday while staying short enough to follow a ramp.
_PHASE_SHIFT_MAX_DAYS = 3
# Multiplicative tolerance around a ``PhaseShift`` prediction (when wider than
# sigma * counting noise). Absorbs weekday weight and ramp variance while
# letting 2x spikes or outages clear the bar.
_PHASE_SHIFT_ALLOWANCE = 1.5
# Min joint counting-noise sigmas for a one-period pair move to count as real
# in ``_phase_shift``: prevents quiet-hour noise from looking settled or
# double-counting a first-period step.
_PHASE_SHIFT_MOVE_SIGMA = 3.0
# Min day-to-day scatter units a bucket must stand out from the prior
# ``_STANDOUT_HOURS`` buckets (``_standout``) to keep its own row inside a
# trend run. Ordinary wander and second steps reach about 4. The first hours of
# a x3 incident start near 5.8, so a bar above that folds them.
_STANDOUT_MIN_SPREAD = 4.5
_STANDOUT_HOURS = 6
# Cycle-to-cycle scatter window: ``_SPREAD_CYCLES`` cycles back within
# +/- ``_SPREAD_REACH`` buckets of the phase, requiring >= ``_SPREAD_MIN_PAIRS``
# pairs above the volume floor so newly launched series fold instead of firing.
_SPREAD_CYCLES = 14
_SPREAD_REACH = 2
_SPREAD_MIN_PAIRS = 10
# Relative stddev floor for fractional series (ratios, averages, SQL levels):
# 4% of robust magnitude suppresses Poisson-like ratio jitter while keeping
# real fractional moves multi-sigma (count series use an absolute 1.0 floor).
_FRACTIONAL_STDDEV_FLOOR_RATIO = 0.04
_FRACTIONAL_STDDEV_FLOOR_EPSILON = 1e-9
# Minimum length of a strictly monotonic run (ending at the evaluated bucket)
# that marks a bucket as part of a *sustained fractional trend*. Such buckets are
# exempted from per-bucket fractional flagging and deferred to the trend-shift
# detector, so a smooth ratio ramp surfaces as one trend row
# instead of a flag on every rung.
_MONOTONIC_TREND_MIN_RUN = 4


def settling_buckets_for(interval: timedelta, delay: timedelta) -> int:
    """Trailing buckets to withhold from anomaly emission for an ingestion ``delay``.

    Converts wall-clock ingestion ``delay`` into whole buckets on ``interval``
    (rounding up so any positive delay withholds at least one bucket).
    """
    if delay <= timedelta(0) or interval <= timedelta(0):
        return 0
    return ceil(delay / interval)


def _fractional_stddev_floor(counts: Sequence[float]) -> float:
    """Magnitude-derived absolute stddev floor for fractional series."""
    magnitudes = [abs(value) for value in counts]
    if not magnitudes:
        return _FRACTIONAL_STDDEV_FLOOR_EPSILON
    magnitude = median(magnitudes)
    if magnitude == 0.0:
        # When >50% of history is zero (such as single-platform parity with
        # min_expected_count=0), fall back to peak magnitude so the floor does
        # not collapse to machine epsilon and fire on a single non-zero bucket.
        magnitude = max(magnitudes)
    return max(magnitude * _FRACTIONAL_STDDEV_FLOOR_RATIO, _FRACTIONAL_STDDEV_FLOOR_EPSILON)


@dataclass(frozen=True)
class AnomalyDetectionSettings:
    baseline_window_buckets: int
    min_history_buckets: int
    sigma_threshold: float
    min_expected_count: float


@dataclass(frozen=True)
class SeriesPoint:
    """One bucket of the analyzed series. ``count`` carries whole counts for
    volume series and fractional values (ratios/averages/sql levels) for
    catalog metrics — the detector is scale-aware either way."""

    bucket: datetime
    count: float


@dataclass(frozen=True)
class DetectedAnomaly:
    bucket: datetime
    actual_count: float
    expected_count: float
    stddev: float
    z_score: float
    direction: str
    # Floored stddev used in the z denominator; chart band is
    # ``expected +- sigma_threshold * effective_stddev`` so outside-band equals flagged.
    effective_stddev: float = 0.0
    # Detection path that produced this row: "phase", "rolling", "trend", or "fractional".
    kind: str = "phase"


@dataclass(frozen=True)
class ForecastPoint:
    bucket: datetime
    expected_count: float
    stddev: float


@dataclass(frozen=True)
class SuppressedRange:
    """Half-open bucket range this pass declined to score because an earlier pass owns it.

    Callers rewriting a window via DELETE-then-INSERT must exclude these ranges
    from the DELETE or they erase the earlier outage announcement.
    """

    start: datetime
    end: datetime


@dataclass(frozen=True)
class BaselinePoint:
    """The band one bucket was judged against, flagged or not.

    ``effective_stddev`` is the floored stddev the z-score divides by, so the
    chart band ``expected_count ± sigma_threshold * effective_stddev`` is the
    detector's own decision boundary for the bucket.
    """

    bucket: datetime
    expected_count: float
    effective_stddev: float
    # Set when the bucket sits outside its band but was deliberately not
    # flagged, and says why: ``"sparse_low"`` (the series is often empty at
    # normally-busy hours, so a low or empty bucket is ordinary for it) or
    # ``"usual_burst"`` (the bucket is no larger than the bursts the series
    # usually produces). See ``_sparse_series``.
    unflagged_reason: str | None = None


@dataclass(frozen=True)
class DetectionResult:
    """Output of one detection pass over its evaluation window.

    ``suppressed_ranges`` names intervals whose existing stored rows must not be
    deleted when replacing window anomalies (not derivable from ``anomalies``).
    """

    anomalies: list[DetectedAnomaly]
    suppressed_ranges: tuple[SuppressedRange, ...] = ()
    # Per-bucket baselines for every scored bucket in the emission window so the
    # chart draws a continuous band. Excludes skipped buckets (short history,
    # below floor, settling, fractional ramps, silent series) and buckets whose
    # per-bucket flag was folded into a trend shift or outage (see ``_drawable_baselines``).
    baselines: tuple[BaselinePoint, ...] = ()


def expand_series(
    points: list[SeriesPoint],
    *,
    interval: timedelta,
    end_exclusive: datetime,
    covered_buckets: set[datetime] | None = None,
) -> list[SeriesPoint]:
    """Zero-fill missing buckets onto the interval grid up to ``end_exclusive``.

    When ``covered_buckets`` is provided, uncovered buckets are excluded rather
    than zero-filled so collection gaps do not read as drops to zero. NaN and
    infinite points are excluded the same way.
    """
    if not points:
        return []

    counts_by_bucket = {point.bucket: point.count for point in points}
    non_finite = {bucket for bucket, count in counts_by_bucket.items() if not isfinite(count)}
    bucket = min(counts_by_bucket)
    expanded: list[SeriesPoint] = []
    while bucket < end_exclusive:
        if bucket in non_finite or (covered_buckets is not None and bucket not in covered_buckets):
            bucket += interval
            continue
        expanded.append(SeriesPoint(bucket=bucket, count=counts_by_bucket.get(bucket, 0)))
        bucket += interval
    return expanded


def _select_seasonal_periods(interval: timedelta, series_length: int) -> tuple[int, ...]:
    interval_seconds = int(interval.total_seconds())
    candidates = _SEASONAL_PERIODS_BY_INTERVAL_SECONDS.get(interval_seconds, ())
    return tuple(
        period for period in candidates if series_length >= period * _MIN_CYCLES_PER_PERIOD
    )


def _rolling_stats(values: Sequence[float]) -> tuple[float, float]:
    mean_value = fmean(values)
    variance = fmean((value - mean_value) ** 2 for value in values)
    return mean_value, sqrt(variance)


def _robust_scale(values: Sequence[float]) -> float:
    if not values:
        return 0.0

    center = median(values)
    absolute_deviations = [abs(value - center) for value in values]
    mad = median(absolute_deviations)
    if mad > 0:
        return 1.4826 * mad

    _mean, stddev = _rolling_stats(values)
    return stddev


def _effective_stddev(
    stddev: float,
    expected_count: float,
    *,
    ratio: float = _RELATIVE_STDDEV_FLOOR_RATIO,
    absolute_floor: float = 1.0,
    poisson: bool = False,
) -> float:
    """Clamp ``stddev`` from below so flat baselines do not produce huge z-scores.

    The floor is the largest of ``absolute_floor``, ``abs(expected_count) * ratio`` and, with
    ``poisson=True``, ``sqrt(expected_count)``. Pass ``poisson`` only on count-shaped per-bucket
    paths, to suppress counting noise. The averaged trend path has an effect-size gate instead.
    """
    relative_floor = max(abs(expected_count) * ratio, absolute_floor)
    if poisson and expected_count > 0:
        relative_floor = max(relative_floor, sqrt(expected_count))
    return max(stddev, relative_floor)


def _clears_volume_gate(
    expected: float,
    settings: AnomalyDetectionSettings,
    *,
    signed: bool,
) -> bool:
    """Return whether ``expected`` clears ``settings.min_expected_count``.

    Uses ``abs(expected)`` when ``signed=True`` so negative-valued fact/SQL
    metrics are judged by magnitude, and signed ``expected`` otherwise.
    """
    return (abs(expected) if signed else expected) >= settings.min_expected_count


def _continues_monotonic_trend(counts: Sequence[float], idx: int) -> bool:
    """Return True if ``counts[idx]`` ends a strict monotonic run of ``_MONOTONIC_TREND_MIN_RUN``.

    Fractional per-bucket path only: defers smooth ramps to the trend-shift
    detector instead of flagging every step, while single jumps still flag.
    """
    if idx < _MONOTONIC_TREND_MIN_RUN:
        return False
    window = counts[idx - _MONOTONIC_TREND_MIN_RUN : idx + 1]
    increasing = all(earlier < later for earlier, later in zip(window, window[1:], strict=False))
    decreasing = all(earlier > later for earlier, later in zip(window, window[1:], strict=False))
    return increasing or decreasing


# Memoize STL/MSTL fits on ``(counts, interval)``: the robust fit dominates scan
# time, and scopes can share an identical series. 64 entries of ~530-float
# triples take a few MB.
_FIT_CACHE_MAX_ENTRIES = 64

_FitComponents = tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]]


@lru_cache(maxsize=_FIT_CACHE_MAX_ENTRIES)
def _fit_components_cached(
    counts: tuple[float, ...],
    interval: timedelta,
) -> _FitComponents | None:
    periods = _select_seasonal_periods(interval, len(counts))
    if not periods:
        return None

    # Constant series decomposes analytically (trend=c, seasonal=0, resid=0),
    # skipping iterative LOESS fits on flat series like single-platform parity.
    if len(set(counts)) == 1:
        level = float(counts[0])
        flat = (0.0,) * len(counts)
        return (level,) * len(counts), flat, flat

    values = np.asarray(counts, dtype=float)

    try:
        if len(periods) == 1:
            result = STL(values, period=periods[0], robust=True).fit()
            seasonal = np.asarray(result.seasonal, dtype=float)
        else:
            result = MSTL(values, periods=periods, stl_kwargs={"robust": True}).fit()
            seasonal_components = np.asarray(result.seasonal, dtype=float)
            seasonal = (
                seasonal_components
                if seasonal_components.ndim == 1
                else seasonal_components.sum(axis=1)
            )
        trend = np.asarray(result.trend, dtype=float)
        residuals = np.asarray(result.resid, dtype=float)
    except Exception:  # noqa: BLE001
        return None

    return tuple(trend.tolist()), tuple(seasonal.tolist()), tuple(residuals.tolist())


def _fit_components(
    counts: Sequence[float],
    *,
    interval: timedelta,
) -> _FitComponents | None:
    """Return cached STL/MSTL ``(trend, seasonal, residuals)`` tuples, or ``None``.

    Used by the trend-shift detector. Returned tuples are shared from
    ``_fit_components_cached`` and must never be mutated by callers.
    """
    return _fit_components_cached(tuple(counts), interval)


def _grid_slots(points: Sequence[SeriesPoint], interval: timedelta) -> list[int]:
    """Return each point's integer slot on ``interval`` relative to ``points[0]``.

    Phase matching and cycle counts must use grid slots rather than list indices
    because ``expand_series`` and ``_present_series`` omit uncovered or missing
    buckets; list indexing would rotate phases across holes.
    """
    origin = points[0].bucket
    return [(point.bucket - origin) // interval for point in points]


def _select_phase_period(interval: timedelta, slot: int) -> int | None:
    """Longest phase period with >= _MIN_PHASE_CYCLES cycles of grid elapsed
    before ``slot`` (so the baseline never includes the point itself)."""
    interval_seconds = int(interval.total_seconds())
    for period in _PHASE_PERIODS_BY_INTERVAL_SECONDS.get(interval_seconds, ()):
        if slot // period >= _MIN_PHASE_CYCLES:
            return period
    return None


@dataclass(frozen=True)
class _Baseline:
    """What a per-bucket path expects of one bucket, before the sigma test.

    ``scale`` is the raw robust spread, ``effective_stddev`` the floored one the
    z-score divides by. Built for EVERY bucket that clears the volume gate, so
    the caller can persist the band even where nothing was flagged.
    """

    expected_count: float
    scale: float
    effective_stddev: float


class _Judgement(NamedTuple):
    """The per-bucket verdict on one bucket: the baseline it was scored against
    (``None`` when it cannot be scored), the baseline kind, and the anomaly, if
    any."""

    baseline: _Baseline | None
    kind: str
    anomaly: DetectedAnomaly | None


def _score_against_baseline(
    point: SeriesPoint,
    baseline: _Baseline,
    settings: AnomalyDetectionSettings,
    *,
    kind: str,
) -> DetectedAnomaly | None:
    z_score = (point.count - baseline.expected_count) / baseline.effective_stddev
    # ``abs(nan) < sigma`` is False, so guard finiteness before flagging.
    if not isfinite(z_score) or abs(z_score) < settings.sigma_threshold:
        return None

    return DetectedAnomaly(
        bucket=point.bucket,
        actual_count=point.count,
        expected_count=baseline.expected_count,
        stddev=baseline.scale,
        z_score=z_score,
        direction="spike" if point.count >= baseline.expected_count else "drop",
        effective_stddev=baseline.effective_stddev,
        kind=kind,
    )


def _rolling_baseline_at(
    counts: list[float],
    idx: int,
    settings: AnomalyDetectionSettings,
    *,
    stddev_absolute_floor: float = 1.0,
    poisson: bool = False,
    signed: bool = False,
) -> _Baseline | None:
    """Seasonality-blind trailing mean. Fallback for series too short to have a
    usable phase period (brand-new scans, very sparse data)."""
    window_start = max(0, idx - settings.baseline_window_buckets)
    baseline = counts[window_start:idx]
    if len(baseline) < settings.min_history_buckets:
        return None

    expected_count, stddev = _rolling_stats(baseline)
    if not _clears_volume_gate(expected_count, settings, signed=signed):
        return None

    effective_stddev = _effective_stddev(
        stddev, expected_count, absolute_floor=stddev_absolute_floor, poisson=poisson
    )
    return _Baseline(expected_count=expected_count, scale=stddev, effective_stddev=effective_stddev)


def _phase_level_window(interval: timedelta, period: int) -> int:
    """Trailing bucket count whose mean defines the current level for phase re-leveling.

    Uses the shortest seasonal cycle (such as 1 day for hourly data) rather than
    the full week period so expectations stay phase-independent while absorbing
    a sustained level shift within one day instead of a full week.
    """
    candidates = _PHASE_PERIODS_BY_INTERVAL_SECONDS.get(int(interval.total_seconds()), ())
    return min(period, min(candidates)) if candidates else period


def _same_phase_indices(slots: Sequence[int], idx: int, period: int) -> list[int]:
    """Indices strictly before ``idx`` that sit at the same phase of the grid."""
    phase = slots[idx] % period
    return [j for j in range(idx) if slots[j] % period == phase]


def _trailing_window(
    counts: Sequence[float], slots: Sequence[int], idx: int, span: int
) -> list[float]:
    """Counts within ``span`` grid slots ending at (and including) ``idx``.

    Sliced by grid distance rather than by list position so a hole in the series
    shortens the window instead of silently stretching it over more real time.
    """
    return list(counts[bisect_left(slots, slots[idx] - span + 1) : idx + 1])


def _seasonal_factors(
    counts: list[float],
    slots: Sequence[int],
    idx: int,
    period: int,
    level_window: int,
    *,
    signed: bool = False,
) -> tuple[list[float], float]:
    """Compute level-normalized seasonal factors for ``idx``'s phase and current level.

    Normalizes same-phase counts by trailing ``level_window`` means on grid slots
    so holes never rotate phases. Returns ``([], 0.0)`` when ``signed=True`` so
    signed series use the raw same-phase median instead of dividing near zero.
    """
    if signed:
        return [], 0.0
    factors: list[float] = []
    for j in _same_phase_indices(slots, idx, period):
        cycle = _trailing_window(counts, slots, j, level_window)
        level = fmean(cycle) if cycle else 0.0
        if level > 0:
            factors.append(counts[j] / level)
    current_cycle = counts[bisect_left(slots, slots[idx] - level_window) : idx]
    current_level = fmean(current_cycle) if current_cycle else 0.0
    return factors, current_level


def _phase_baseline_at(
    counts: list[float],
    slots: Sequence[int],
    idx: int,
    period: int,
    settings: AnomalyDetectionSettings,
    *,
    level_window: int,
    stddev_absolute_floor: float = 1.0,
    poisson: bool = False,
    signed: bool = False,
) -> _Baseline | None:
    """The bucket's expectation from the same phase (e.g. same hour-of-week) of
    prior cycles, re-leveled to the CURRENT level. Median + MAD are robust to past
    anomalies and sharp seasonal shapes; the plain same-phase median would lag a
    sustained level shift by the cycles it spans. An all-zero or signed history has
    no safe level to divide by and uses that plain median
    (:func:`_seasonal_factors`)."""
    same_phase = [counts[j] for j in _same_phase_indices(slots, idx, period)]
    if not same_phase:
        return None

    factors, current_level = _seasonal_factors(
        counts, slots, idx, period, level_window, signed=signed
    )
    if factors and current_level > 0:
        expected_count = median(factors) * current_level
        scale = _robust_scale(factors) * current_level
    else:
        expected_count = median(same_phase)
        scale = _robust_scale(same_phase)

    if not _clears_volume_gate(expected_count, settings, signed=signed):
        return None

    effective_stddev = _effective_stddev(
        scale,
        expected_count,
        ratio=_PHASE_STDDEV_FLOOR_RATIO,
        absolute_floor=stddev_absolute_floor,
        poisson=poisson,
    )
    return _Baseline(expected_count=expected_count, scale=scale, effective_stddev=effective_stddev)


class LevelShift(NamedTuple):
    """Size of a trend run's change at one bucket: scaled (``ratio``) or added (``delta``).

    With ``level > 0`` (the prior cycle's mean) only the share the expectation lacks applies.
    With ``level == 0`` both apply in full, since the trend registers only part of a sharp step.
    ``scatter`` is in units of counting noise. ``floor`` is the series' absolute noise floor.
    ``standout`` comes from ``_standout`` and is ``None`` when the history is too short.
    """

    ratio: float | None
    delta: float | None
    level: float = 0.0
    scatter: float = 0.0
    floor: float = 0.0
    standout: float | None = None


class Unsized(NamedTuple):
    """A bucket in a run that no size of the run's change can be trusted for:
    its partner held a one-off against the run's way (``_held_a_one_off``), or
    neither the run's raw moves nor the trend's move give a size. Only
    ``standout`` is known, as on ``LevelShift``, with the bucket's own move
    measured against ``_standout_partner`` instead of its raw partner."""

    standout: float | None = None


class PhaseShift(NamedTuple):
    """Raw-count shift predictions ``(value, noise)`` for one bucket from ``_phase_shift``.

    Moves the bucket's one-period-earlier partner by reference pairs' ratios
    (``scaled``) or additions (``added``) with propagated counting noise.
    ``floor`` and ``standout`` are as on ``LevelShift``.
    """

    scaled: tuple[tuple[float, float], ...]
    added: tuple[tuple[float, float], ...] = ()
    floor: float = 0.0
    standout: float | None = None


class _RunMember(NamedTuple):
    """One bucket of a trend run: its index, its point, the trend one period
    earlier, the residual spread and band it was judged with, and its z-score."""

    idx: int
    point: SeriesPoint
    pre_shift_level: float
    scale: float
    effective_stddev: float
    z_score: float


def _trend_level_shifts(
    side: Sequence[_RunMember],
    trend: Sequence[float],
    *,
    rising: bool,
    min_level: float,
) -> dict[int, LevelShift]:
    """Compute furthest earlier trend shift in ``side`` for each bucket.

    Excludes the bucket itself and later buckets (except at the run's first
    bucket) so edge spikes do not explain themselves and later growth does not
    fold earlier rows. Omits ratios when ``pre_shift_level < min_level``.
    """
    ratios = sorted(
        (
            (trend[member.idx] / member.pre_shift_level, member.idx)
            for member in side
            if member.pre_shift_level > 0
            and member.pre_shift_level >= min_level
            and trend[member.idx] > 0
        ),
        reverse=rising,
    )
    deltas = sorted(
        ((trend[member.idx] - member.pre_shift_level, member.idx) for member in side),
        reverse=rising,
    )
    first = min(member.idx for member in side)

    def furthest(moves: list[tuple[float, int]], idx: int) -> float | None:
        # Sorted furthest first: the first one before the bucket is the furthest.
        # The run's first bucket has none before it and takes the rest of the
        # run, as it is where the run's own trend row is dated, and that row
        # outranks a per-bucket row there anyway.
        return next((move for move, at in moves if at < idx or (idx == first and at != idx)), None)

    return {
        member.idx: LevelShift(
            ratio=furthest(ratios, member.idx), delta=furthest(deltas, member.idx)
        )
        for member in side
    }


def _raw_level_shift(
    moves: Sequence[tuple[float, float]], *, min_level: float, level: float
) -> LevelShift:
    """Fit one shift shape (scaled ratio or flat delta) to a prior cycle's raw moves.

    Picks whichever shape minimizes median noise-normalized residual across both
    quiet and busy hours. Computes a ratio only when at least half of pairs have
    ``before >= min_level``.
    """

    def scatter(
        residual: Callable[[float, float], float], noise: Callable[[float], float]
    ) -> float:
        return median(
            abs(residual(count, before)) / sqrt(max(noise(before), 1.0)) for count, before in moves
        )

    delta = median(count - before for count, before in moves)
    added = scatter(
        lambda count, before: count - before - delta,
        lambda before: max(before + delta, 0.0) + before,
    )
    scalable = [count / before for count, before in moves if before > 0 and before >= min_level]
    if len(scalable) * 2 >= len(moves):
        ratio = median(scalable)
        scaled = scatter(
            lambda count, before: count - before * ratio,
            lambda before: before * ratio * (1 + ratio),
        )
        if scaled <= added:
            return LevelShift(ratio=ratio, delta=None, level=level, scatter=scaled)
    return LevelShift(ratio=None, delta=delta, level=level, scatter=added)


def _log_move(count: float, before: float, floor: float) -> float:
    """How far ``count`` sits from ``before``, as a log ratio kept finite at 0
    by the series' own absolute noise floor (1 on counts, a few percent of the
    level on a fractional series)."""
    return log((max(count, 0.0) + floor) / (max(before, 0.0) + floor))


def _standout(
    expanded: Sequence[SeriesPoint],
    slots: Sequence[int],
    index_by_slot: Mapping[int, int],
    idx: int,
    *,
    cycle: int,
    period: int,
    rising: bool,
    min_level: float,
    noise_floor: float,
    earliest_slot: int,
    partner: float | None = None,
) -> float | None:
    """Measure how far ``idx`` stands out in the run's direction from recent buckets.

    Divides ``idx``'s period-over-period log move (minus median of prior
    ``_STANDOUT_HOURS`` moves) by cycle-to-cycle scatter over ``_SPREAD_CYCLES``
    from ``earliest_slot`` onward. Returns ``None`` below ``_SPREAD_MIN_PAIRS``.
    """
    here = slots[idx]

    def move(slot: int) -> float | None:
        if slot - period < earliest_slot:
            return None
        at, before = index_by_slot.get(slot), index_by_slot.get(slot - period)
        if at is None or before is None:
            return None
        return _log_move(expanded[at].count, expanded[before].count, noise_floor)

    own = move(here)
    if own is not None and partner is not None:
        own = _log_move(expanded[idx].count, partner, noise_floor)
    recent = [move(here - back) for back in range(1, _STANDOUT_HOURS + 1)]
    if own is None or any(value is None for value in recent):
        return None
    reach = min(_SPREAD_REACH, (cycle - 1) // 2)
    moves: list[float] = []
    for back in range(1, _SPREAD_CYCLES + 1):
        for offset in range(-reach, reach + 1):
            slot = here - back * cycle + offset
            if slot - cycle < earliest_slot:
                continue
            at, before = index_by_slot.get(slot), index_by_slot.get(slot - cycle)
            if at is None or before is None:
                continue
            louder = max(expanded[at].count, expanded[before].count)
            if louder <= 0 or louder < min_level:
                continue
            moves.append(abs(_log_move(expanded[at].count, expanded[before].count, noise_floor)))
    if len(moves) < _SPREAD_MIN_PAIRS:
        return None
    spread = median(moves)
    if spread <= 0:
        return None
    lift = own - median(value for value in recent if value is not None)
    return (lift if rising else -lift) / spread


def _partner_weeks(
    expanded: Sequence[SeriesPoint],
    slots: Sequence[int],
    index_by_slot: Mapping[int, int],
    idx: int,
    period: int,
) -> tuple[float, tuple[float, ...]] | None:
    """A bucket's partner one period earlier, and its own hour in the one or
    two periods before that (as far as the history reaches)."""
    partner_idx = index_by_slot.get(slots[idx] - period)
    if partner_idx is None:
        return None
    earlier = (index_by_slot.get(slots[idx] - back * period) for back in (2, 3))
    return expanded[partner_idx].count, tuple(
        expanded[at].count for at in earlier if at is not None
    )


def _typical_partner(partner: float, weeks: Sequence[float], *, rising: bool) -> float:
    """Return the pre-shift partner count, swapping out a partner one-off if present.

    Replaces ``partner`` with the furthest value in ``weeks`` in the run's
    direction when that value departs by ``_TREND_MIN_RELATIVE_SHIFT``.
    """
    furthest = (max if rising else min)((partner, *weeks))
    return furthest if _departs_from_pre_shift(furthest, partner) else partner


def _standout_partner(partner: float, weeks: Sequence[float], *, rising: bool) -> float:
    """Return the partner count used by ``_standout`` for an ``Unsized`` bucket.

    Takes the median of ``partner`` and the two earlier periods, so a single odd week
    drops out. With fewer than two it uses ``_typical_partner``. The result is never below
    ``partner`` on a rise or above it on a fall, so it can only lower the standout.
    """
    if len(weeks) < 2:
        return _typical_partner(partner, weeks, rising=rising)
    return (max if rising else min)(partner, median((partner, *weeks)))


def _held_a_one_off(
    partner: float, weeks: Sequence[float], *, rising: bool, noise_floor: float, poisson: bool
) -> bool:
    """Return whether ``partner`` held a one-off against the run's direction.

    True when ``_typical_partner`` differs from ``partner`` by more than
    ``_PHASE_SHIFT_MOVE_SIGMA`` times their joint noise.
    """
    typical = _typical_partner(partner, weeks, rising=rising)
    noise = sqrt(
        sum((max(value, 0.0) if poisson else 0.0) + noise_floor**2 for value in (partner, typical))
    )
    return abs(partner - typical) > _PHASE_SHIFT_MOVE_SIGMA * noise


def _phase_shift(
    expanded: Sequence[SeriesPoint],
    slots: Sequence[int],
    index_by_slot: Mapping[int, int],
    idx: int,
    *,
    cycle: int,
    period: int,
    rising: bool,
    min_level: float,
    noise_floor: float,
    poisson: bool,
) -> PhaseShift | None:
    """Predict one bucket's shifted level from raw counts at or before ``idx``.

    Returns ``PhaseShift(())`` (settled) when the bucket's partner already moved beyond noise and
    at least half as far as the references (the same hour on the days before). A settled bucket
    folds, because a second step and an incident look alike in their first hours.
    Falls use added amounts only without a ratio: their noise would hide a second drop.
    """
    partner_idx = index_by_slot.get(slots[idx] - period)
    if cycle >= period or partner_idx is None:
        return None

    def count_at(slot: int) -> float | None:
        at = index_by_slot.get(slot)
        return None if at is None else expanded[at].count

    def moved(count: float, before: float) -> bool:
        return (
            (count > before) == rising
            and max(count, before) >= min_level
            and _departs_from_pre_shift(count, before)
        )

    def variance(value: float) -> float:
        return (max(value, 0.0) if poisson else 0.0) + noise_floor * noise_floor

    def partner_move(slot: int) -> float | None:
        """The log move of the pair ending at ``slot``'s partner, if it moved
        the run's way by more than its counting noise."""
        partner, partners_partner = count_at(slot - period), count_at(slot - 2 * period)
        if (
            partner is None
            or partners_partner is None
            or not moved(partner, partners_partner)
            or abs(partner - partners_partner)
            <= _PHASE_SHIFT_MOVE_SIGMA * sqrt(variance(partner) + variance(partners_partner))
        ):
            return None
        return _log_move(partner, partners_partner, noise_floor)

    def scaled(base: float, earlier: float, before: float) -> tuple[float, float] | None:
        if base <= 0 or base < min_level or before <= 0 or before < min_level:
            return None
        value = base * earlier / before
        relative = variance(base) / base**2 + variance(before) / before**2
        relative += variance(earlier) / max(earlier, noise_floor) ** 2
        return value, sqrt(value * value * relative + variance(value))

    here = slots[idx]
    partner = expanded[partner_idx].count
    references: list[tuple[float, float]] = []
    for day in range(1, _PHASE_SHIFT_MAX_DAYS + 1):
        slot = here - day * cycle
        earlier, before = count_at(slot), count_at(slot - period)
        if earlier is None or before is None or not moved(earlier, before):
            break
        references.append((earlier, before))
    own_partner_move = partner_move(here)
    if references:
        change = median(_log_move(earlier, before, noise_floor) for earlier, before in references)
        settled = own_partner_move is not None and 2 * abs(own_partner_move) >= abs(change)
    else:
        # The bucket's hour shows no move on the day before, but its partner
        # moved, so the change is over a period old. Do not compare with the
        # bucket's own move: it includes any incident on top of the change.
        settled = own_partner_move is not None

    if settled:
        # Change is over one period old; fold same-direction rows.
        return PhaseShift(())

    # Use partner as pre-change base unless it held a one-off against the run.
    base = _typical_partner(
        partner,
        [count for back in (2, 3) if (count := count_at(here - back * period)) is not None],
        rising=rising,
    )
    by_ratio = [p for p in (scaled(base, *pair) for pair in references) if p]
    if not by_ratio and len(references) < _PHASE_SHIFT_MAX_DAYS:
        return None
    added = []
    for earlier, before in references if rising or not by_ratio else ():
        value = base + earlier - before
        noise = sqrt(variance(base) + variance(earlier) + variance(before) + variance(value))
        added.append((value, noise))
    return PhaseShift(tuple(by_ratio), tuple(added), noise_floor)


@dataclass(frozen=True)
class TrendShiftResult:
    """Trend-shift anomalies plus per-bucket claim metadata for suppression.

    ``shifted_buckets`` and ``shift_directions`` cover owned runs so only
    same-direction rows fold. ``shift_sizes`` holds ``PhaseShift``, ``LevelShift``,
    or ``Unsized`` per bucket (empty on signed series, where all same-direction fold).
    """

    anomalies: list[DetectedAnomaly]
    shifted_buckets: frozenset[datetime]
    shift_directions: Mapping[datetime, str] = field(default_factory=dict)
    shift_sizes: Mapping[datetime, LevelShift | PhaseShift | Unsized] = field(default_factory=dict)


def _explained_by_phase(
    anomaly: DetectedAnomaly, phase: PhaseShift, settings: AnomalyDetectionSettings
) -> bool:
    """Return whether ``anomaly`` fits any ``PhaseShift`` prediction.

    Accepts within ``_PHASE_SHIFT_ALLOWANCE`` factor or ``sigma * noise`` (wider).
    Zero actuals need a scaled prediction below ``min_expected_count`` or within
    ``sigma * floor`` of zero. Empty predictions (settled) fold the row.
    """
    actual = anomaly.actual_count
    if not phase.scaled and not phase.added:
        return True
    if actual <= 0:
        return any(
            value < settings.min_expected_count or value <= settings.sigma_threshold * phase.floor
            for value, _ in phase.scaled
        )
    for value, noise in (*phase.scaled, *phase.added):
        if anomaly.direction == "spike":
            reach = max(value * _PHASE_SHIFT_ALLOWANCE, value + settings.sigma_threshold * noise)
            if actual <= reach:
                return True
        else:
            reach = min(value / _PHASE_SHIFT_ALLOWANCE, value - settings.sigma_threshold * noise)
            if actual >= reach:
                return True
    return False


def _explained_by_shift(
    anomaly: DetectedAnomaly,
    shift: LevelShift | PhaseShift | Unsized | None,
    settings: AnomalyDetectionSettings,
) -> bool:
    """Return whether a same-direction per-bucket row is explained by its trend run.

    Scores against ``PhaseShift`` or ``LevelShift`` (never narrowing bands; zero
    actuals need moved expectation below volume/noise floor) and folds unless
    ``_stands_out`` holds. ``Unsized`` buckets depend solely on ``_stands_out``.
    """
    if shift is None or anomaly.effective_stddev <= 0:
        return True
    if isinstance(shift, Unsized):
        return not _stands_out(shift)
    if isinstance(shift, PhaseShift):
        fits = _explained_by_phase(anomaly, shift, settings)
    else:
        fits = _explained_by_level(anomaly, shift, settings)
    return fits or not _stands_out(shift)


def _stands_out(shift: LevelShift | PhaseShift | Unsized) -> bool:
    """Return whether ``shift.standout`` clears ``_STANDOUT_MIN_SPREAD``.

    Requires the bucket to stand out from prior hours relative to day-to-day
    scatter; returns ``False`` when history is too short (``None``).
    """
    return shift.standout is not None and shift.standout >= _STANDOUT_MIN_SPREAD


def _explained_by_level(
    anomaly: DetectedAnomaly, shift: LevelShift, settings: AnomalyDetectionSettings
) -> bool:
    """Whether a bucket sits where a ``LevelShift`` puts it; see
    ``_explained_by_shift``."""
    expected = anomaly.expected_count
    judged: list[tuple[float, float]] = []
    if shift.ratio is not None:
        # Measured on the raw moves, the expectation already carries a scaled
        # change in full; only the band's floor (``scatter``) is left to apply.
        ratio = 1.0 if shift.level > 0 else shift.ratio
        judged.append((expected * ratio, anomaly.effective_stddev * max(ratio, 1.0)))
    if shift.delta is not None and anomaly.actual_count > 0:
        # Measured on the raw moves, the expectation already took in the
        # bucket's own share of the added amount (its seasonal factor,
        # expected / level), not all of it.
        carried = expected / shift.level if shift.level > 0 else 0.0
        moved = expected + shift.delta * (1.0 - carried)
        if moved > 0:
            judged.append((moved, anomaly.effective_stddev))
    if not judged:
        judged.append((expected, anomaly.effective_stddev))
    bands = [
        (moved, max(band, 1.4826 * shift.scatter * sqrt(max(moved, 1.0)))) for moved, band in judged
    ]
    if anomaly.actual_count <= 0:
        # With ``min_expected_count`` 0 (platform parity) the first test never
        # passes, so an expectation within ``sigma * floor`` of zero also
        # explains a zero. Do not use the band here: near zero it is wide
        # enough to hide a night outage.
        return any(
            moved < settings.min_expected_count or moved <= settings.sigma_threshold * shift.floor
            for moved, _ in bands
        )
    z_scores = [(anomaly.actual_count - moved) / band for moved, band in bands]
    if anomaly.direction == "spike":
        return min(z_scores) < settings.sigma_threshold
    return max(z_scores) > -settings.sigma_threshold


def _departs_from_pre_shift(actual: float, reconstructed: float) -> bool:
    """Whether a bucket's RAW value left its pre-shift expectation.

    Uses the trend path's own relative effect-size bar, against the larger of
    the two magnitudes so it stays defined near zero — a bucket inside normal
    noise is not where a level change began.
    """
    reference = max(abs(actual), abs(reconstructed))
    if reference <= 0:
        return False
    return abs(actual - reconstructed) / reference >= _TREND_MIN_RELATIVE_SHIFT


def _detect_trend_shift(  # noqa: C901
    expanded: list[SeriesPoint],
    components: _FitComponents,
    *,
    evaluation_start: datetime,
    settings: AnomalyDetectionSettings,
    interval: timedelta,
    stddev_absolute_floor: float = 1.0,
    signed: bool = False,
    poisson: bool = True,
    emission_end: datetime | None = None,
) -> TrendShiftResult:
    """Catch slow/sustained level drifts the per-bucket phase baseline absorbs.

    Operates purely on the *deseasonalized* trend component, so it can never be
    phase-locked: it compares the trend level now against the trend exactly one
    seasonal cycle ago, scaled by the robust spread of residuals.
    """
    trend, seasonal, residuals = components
    slots = _grid_slots(expanded, interval)
    index_by_slot = {slot: index for index, slot in enumerate(slots)}
    period = _select_phase_period(interval, slots[-1])
    if period is None:
        return TrendShiftResult(anomalies=[], shifted_buckets=frozenset())

    anomalies: list[DetectedAnomaly] = []
    shifted_buckets: set[datetime] = set()
    shift_directions: dict[datetime, str] = {}
    shift_sizes: dict[datetime, LevelShift | PhaseShift | Unsized] = {}
    cycle = _phase_level_window(interval, period)
    # The seasonal part of ``required_history_buckets``: every scan loads at
    # least this much before its window, whatever a scope's baseline override.
    periods = _PHASE_PERIODS_BY_INTERVAL_SECONDS.get(int(interval.total_seconds()), ())
    guaranteed_history = max(periods) * _MIN_PHASE_CYCLES if periods else 0

    min_level = settings.min_expected_count

    def claim(run: list[_RunMember]) -> None:
        for member in run:
            shifted_buckets.add(member.point.bucket)
            shift_directions[member.point.bucket] = "spike" if member.z_score > 0 else "drop"
        if signed:
            return
        for rising in {member.z_score > 0 for member in run}:
            side = [member for member in run if (member.z_score > 0) == rising]
            by_trend = _trend_level_shifts(side, trend, rising=rising, min_level=min_level)
            for member in side:
                if member.point.bucket < evaluation_start:
                    continue  # no per-bucket row to judge there
                standout_against = partial(
                    _standout,
                    expanded,
                    slots,
                    index_by_slot,
                    member.idx,
                    cycle=cycle,
                    period=period,
                    rising=rising,
                    min_level=min_level,
                    noise_floor=stddev_absolute_floor,
                    earliest_slot=slots[member.idx] - guaranteed_history,
                )
                standout = standout_against()
                # The bucket's own raw counts first: they are the same in
                # every scan, and they compare a weekday with itself.
                phase = _phase_shift(
                    expanded,
                    slots,
                    index_by_slot,
                    member.idx,
                    cycle=cycle,
                    period=period,
                    rising=rising,
                    min_level=min_level,
                    noise_floor=stddev_absolute_floor,
                    poisson=poisson,
                )
                if phase is not None:
                    shift_sizes[member.point.bucket] = phase._replace(standout=standout)
                    continue
                # Only the cycle BEFORE the bucket, the same trailing window
                # ``_seasonal_factors`` re-levels to: it leaves the bucket
                # itself out.
                start = bisect_left(slots, slots[member.idx] - cycle)
                prior = [
                    (expanded[other].count, expanded[partner].count)
                    for other in range(start, member.idx)
                    if (partner := index_by_slot.get(slots[other] - period)) is not None
                ]
                # Fit raw moves only once >=75% of the prior cycle departed in
                # the run's direction (tested on raw counts, not STL run
                # membership); earlier hours look identical to short spikes.
                departed = sum(
                    (count > before) == rising and _departs_from_pre_shift(count, before)
                    for count, before in prior
                )
                whole_day = len(prior) >= cycle and departed * 4 >= len(prior) * 3
                raw = (
                    _raw_level_shift(
                        prior,
                        min_level=min_level,
                        level=fmean(point.count for point in expanded[start : member.idx]),
                    )
                    if whole_day
                    else None
                )
                # A partner holding a one-off against the run biases both the
                # baseline and trend, so mark the bucket ``Unsized`` and score
                # standout against ``_standout_partner``.
                weeks = _partner_weeks(expanded, slots, index_by_slot, member.idx, period)
                unsized = Unsized(
                    standout
                    if weeks is None
                    else standout_against(partner=_standout_partner(*weeks, rising=rising))
                )
                if weeks is not None and _held_a_one_off(
                    *weeks, rising=rising, noise_floor=stddev_absolute_floor, poisson=poisson
                ):
                    shift_sizes[member.point.bucket] = unsized
                    continue
                if raw is not None and raw.scatter <= _SHAPE_FIT_MAX_SCATTER:
                    shift_sizes[member.point.bucket] = raw._replace(
                        floor=stddev_absolute_floor, standout=standout
                    )
                elif (
                    by_trend[member.idx].ratio is not None
                    and weeks is not None
                    and weeks[0] >= min_level
                ):
                    shift_sizes[member.point.bucket] = by_trend[member.idx]._replace(
                        floor=stddev_absolute_floor, standout=standout
                    )
                else:
                    # No size is trusted: the trend gave no ratio, or the
                    # bucket's partner is missing or under the volume floor (a
                    # launch's first day). Do not use the trend's added amount:
                    # it lags a launch by hours, so normal launch hours would
                    # look like spikes. The row folds unless it stands out.
                    shift_sizes[member.point.bucket] = unsized

    # Collapse each contiguous shifted run into one row, anchored at the first bucket whose RAW
    # value departs from its pre-shift expectation. The centered STL bend moves on every refit.
    # Never re-anchor a run anchored before ``evaluation_start``: callers clear only the window, so
    # each scan would add a row. That run and one still settling claim their buckets without a row
    # here, because another scan emits it. A run whose anchor is gated out claims nothing, or its
    # per-bucket rows would fold with no row in their place.
    runs: list[list[_RunMember]] = []
    current_run: list[_RunMember] = []
    for idx, point in enumerate(expanded):
        # "One period ago" is a position on the GRID, not ``idx - period``: with
        # a bucket missing, the list offset lands on a neighbouring hour and the
        # comparison is no longer like-with-like. A bucket whose partner was
        # never collected has no comparison to make and is skipped.
        previous_idx = index_by_slot.get(slots[idx] - period)
        if previous_idx is None:
            continue

        pre_shift_level = trend[previous_idx]
        if not _clears_volume_gate(trend[idx], settings, signed=signed):
            if current_run:
                runs.append(current_run)
                current_run = []
            continue

        scale = _robust_scale(residuals[previous_idx:idx])
        effective_stddev = _effective_stddev(
            scale,
            trend[idx],
            ratio=_TREND_STDDEV_FLOOR_RATIO,
            absolute_floor=stddev_absolute_floor,
        )
        level_change = trend[idx] - pre_shift_level
        z_score = level_change / effective_stddev
        # Relative effect-size gate: the level must move by a visible fraction of
        # the level, not just clear the sigma bar. Referenced against the larger
        # of the two levels so it stays well-defined near zero.
        reference_level = max(abs(pre_shift_level), abs(trend[idx]))
        relative_change = abs(level_change) / reference_level if reference_level > 0 else 0.0
        is_shifted = (
            isfinite(z_score)
            and abs(z_score) >= settings.sigma_threshold
            and relative_change >= _TREND_MIN_RELATIVE_SHIFT
        )
        if not is_shifted:
            if current_run:
                runs.append(current_run)
                current_run = []
            continue
        current_run.append(
            _RunMember(idx, point, pre_shift_level, scale, effective_stddev, z_score)
        )
    if current_run:
        runs.append(current_run)

    for run in runs:
        anchor = next(
            (
                member
                for member in run
                if _departs_from_pre_shift(
                    member.point.count, member.pre_shift_level + seasonal[member.idx]
                )
            ),
            None,
        )
        if anchor is None:
            continue
        idx, point, pre_shift_level, scale, effective_stddev, z_score = anchor
        if point.bucket < evaluation_start:
            # Emitted (and frozen) by an earlier scan: still the same incident.
            claim(run)
            continue
        if emission_end is not None and point.bucket >= emission_end:
            # Still settling: a later scan emits the row, so the run already
            # owns its buckets.
            claim(run)
            continue

        # Reconstruct what this bucket would have been without the level shift so
        # the surfaced expected_count stays interpretable per bucket.
        reconstructed = pre_shift_level + seasonal[idx]
        # The clamp exists only because a negative reconstruction is meaningless
        # for a non-negative series. On a signed series it IS the answer, so
        # clamping it to 0.0 would both hide the real expectation and hand the
        # gate below a value the floor rejects.
        expected_count = reconstructed if signed else max(reconstructed, 0.0)
        # The volume gate above tests the deseasonalized trend, but the quantity
        # we PERSIST as expected_count is this per-bucket reconstruction — a
        # different number that can sit below the floor the project configured,
        # so a signal could surface claiming an expectation under the user's
        # min_expected_count. Gate the reported value too.
        if not _clears_volume_gate(expected_count, settings, signed=signed):
            continue
        # Skip degenerate 0-vs-0 rows (possible when ``min_expected_count == 0``
        # and a negative reconstruction clamps to 0.0, which ``>=`` would label
        # a spike). Test ``== 0.0`` (not ``<= 0.0``) so a 0 actual against a
        # negative signed expectation still flags.
        if expected_count == 0.0 and point.count == 0.0:
            continue
        # Direction is derived from the ACTUAL point vs the reconstructed
        # expected level, not from the sign of the trend z-score.
        # The z-score is computed on the deseasonalized trend delta, which can
        # disagree with where the raw point sits relative to its expected band
        # once the seasonal component is added back — so a point above expected
        # must read "spike" and below "drop" no matter the trend-delta sign.
        anomalies.append(
            DetectedAnomaly(
                bucket=point.bucket,
                actual_count=point.count,
                expected_count=expected_count,
                stddev=scale,
                z_score=z_score,
                direction="spike" if point.count >= expected_count else "drop",
                effective_stddev=effective_stddev,
                kind="trend",
            )
        )
        claim(run)

    return TrendShiftResult(
        anomalies=anomalies,
        shifted_buckets=frozenset(shifted_buckets),
        shift_directions=shift_directions,
        shift_sizes=shift_sizes,
    )


# Below this hourly rate counting noise exceeds a quarter of the mean.
_SMALL_HOURLY_RATE = 16
_DEFICIT_HOURS = 6


def _small_count_drop(
    points: Sequence[SeriesPoint],
    counts: Sequence[float],
    slots: Sequence[int],
    idx: int,
    settings: AnomalyDetectionSettings,
) -> DetectedAnomaly | None:
    """Detect a sustained deficit when counting noise hides each hourly drop.

    Compare a six-hour total with the same hours over the preceding two
    weeks. At fewer than 16 events per hour the Poisson noise alone exceeds
    25% of the rate. Keep the project's volume gate in hourly units.
    """
    width = _DEFICIT_HOURS
    start = idx + 1 - width
    if (
        start < max(336, settings.min_history_buckets)
        or slots[idx] - slots[start - 336] != 336 + width - 1
    ):
        return None
    window = counts[start : idx + 1]
    observed = sum(window)
    if min(window) <= 0 or observed >= width * _SMALL_HOURLY_RATE:
        return None
    totals = [sum(counts[start - lag : idx + 1 - lag]) for lag in range(24, 337, 24)]
    # Cap the daily reference by the last two matching weekdays.
    weekly = totals[6::7]
    expected = min(median(totals), fmean(weekly))
    if (
        min(totals) <= 0
        or expected >= width * _SMALL_HOURLY_RATE
        or expected < width * settings.min_expected_count
        or observed >= min(weekly)
    ):
        return None
    # Guard against a prior level change. The reference day ends before
    # the test window, so the drop cannot depress its own baseline.
    previous = sum(counts[start - 24 : start])
    typical = median(sum(counts[start - lag : start - lag + 24]) for lag in range(24, 337, 24))
    if typical <= 0:
        return None
    ratio = min(1.0, previous / typical)
    expected *= ratio
    if expected <= observed or expected < width * settings.min_expected_count:
        return None
    # Signed root Poisson deviance, with extra dispersion from past totals.
    scale = _robust_scale(totals)
    spread = max(sqrt(expected), scale)
    deviance = 2 * (expected - observed + observed * log(observed / expected))
    z = -sqrt(max(0.0, deviance)) * sqrt(expected) / spread
    if not isfinite(z) or -z < settings.sigma_threshold:
        return None
    # As with other trends, report this hour's actual and expectation.
    rates = [
        ratio * median(counts[j - lag] for lag in range(24, 337, 24)) for j in range(start, idx + 1)
    ]
    if sum(value < rate for value, rate in zip(window, rates, strict=True)) <= len(window) // 2:
        return None
    hour = min(rates[-1], ratio * fmean((counts[idx - 168], counts[idx - 336])))
    if counts[idx] >= hour or hour < settings.min_expected_count:
        return None
    return DetectedAnomaly(
        bucket=points[idx].bucket,
        actual_count=counts[idx],
        expected_count=hour,
        stddev=scale / width,
        effective_stddev=spread / width,
        z_score=z,
        direction="drop",
        kind="trend",
    )


def _silent_run_baseline(
    counts: Sequence[float], slots: Sequence[int], idx: int, settings: AnomalyDetectionSettings
) -> _Baseline | None:
    """Score a 2-to-6-hour consecutive zero run against prior totals for the same hours.

    Expresses the sum's band in hourly units. Requires a continuously active
    24-hour day before the run and no grid holes across the prior 168 hours.
    """
    if idx < 1 or counts[idx] != 0 or counts[idx - 1] != 0:
        return None
    start = idx - 1
    while start > 0 and counts[start - 1] == 0 and idx - start < 6:
        start -= 1
    width = idx - start + 1
    if width > 6 or start < max(168, settings.min_history_buckets):
        return None
    if slots[idx] - slots[start - 168] != 168 + width - 1:
        return None
    previous = counts[start - 24 : start]
    if min(previous) <= 0 or fmean(previous) < settings.min_expected_count:
        return None
    totals = [sum(counts[start - lag : idx + 1 - lag]) for lag in range(24, 169, 24)]
    if min(totals) <= 0:
        return None
    expected = min(median(totals), totals[-1])
    if expected / width < settings.min_expected_count:
        return None
    scale = _robust_scale(totals)
    spread = _effective_stddev(scale, expected, ratio=_PHASE_STDDEV_FLOOR_RATIO, poisson=True)
    return _Baseline(expected / width, scale / width, spread / width)


def _collapse_outage_runs(
    anomalies: list[DetectedAnomaly],
    expanded: list[SeriesPoint],
    *,
    slots: Sequence[int],
    interval: timedelta,
    evaluation_start: datetime,
) -> tuple[list[DetectedAnomaly], tuple[SuppressedRange, ...]]:
    """Collapse each contiguous zero run (count-shaped only) to one outage row.

    Anchors at the first normally-busy bucket (:func:`_outage_anchor`) and keeps
    the first flagged bucket at or after it (gaps do not split runs). Runs
    anchored before ``evaluation_start`` return a :class:`SuppressedRange`.
    """
    counts = [point.count for point in expanded]
    runs: list[tuple[int, int]] = []
    index = 0
    while index < len(expanded):
        if counts[index] > 0:
            index += 1
            continue
        start = index
        while index < len(expanded) and counts[index] <= 0:
            index += 1
        runs.append((start, index))
    if not runs:
        return anomalies, ()

    in_a_run: set[datetime] = set()
    # Buckets kept out of the runs: at most one per run, and only for a run
    # whose anchor this pass is responsible for announcing.
    kept: set[datetime] = set()
    suppressed: list[SuppressedRange] = []
    for start, end in runs:
        run_buckets = {expanded[position].bucket for position in range(start, end)}
        in_a_run |= run_buckets
        anchor = _outage_anchor(expanded, counts, slots, interval, start=start, end=end)
        if anchor < evaluation_start:
            # Owned by an earlier pass; protect the run if it overlaps this
            # window because the earlier announcement may sit after ``anchor``.
            run_end = expanded[end - 1].bucket + interval
            if run_end > evaluation_start:
                # Report only overlapping runs so old quiet gaps do not emit
                # extra delete-exclusion clauses.
                suppressed.append(SuppressedRange(start=expanded[start].bucket, end=run_end))
            continue
        # The anchor is where the scope stopped behaving normally, which is not
        # necessarily a bucket the detector flagged: the trend detector may have
        # claimed it, or its own phase may be too quiet to score. Announce at the
        # first flagged bucket AT OR AFTER it, or the run is silenced by the very
        # anchor meant to give it a voice.
        candidates = sorted(
            anomaly.bucket
            for anomaly in anomalies
            if anomaly.bucket in run_buckets and anomaly.bucket >= anchor
        )
        if candidates:
            kept.add(candidates[0])
    collapsed = [
        anomaly
        for anomaly in anomalies
        # Anomalies outside any run of empty buckets are untouched — this
        # collapses outages, not spikes.
        if anomaly.bucket not in in_a_run or anomaly.bucket in kept
    ]
    return collapsed, tuple(suppressed)


def _outage_anchor(
    expanded: list[SeriesPoint],
    counts: Sequence[float],
    slots: Sequence[int],
    interval: timedelta,
    *,
    start: int,
    end: int,
) -> datetime:
    """Return the first bucket in ``[start, end)`` whose pre-run same-phase median > 0.

    Computed from pre-run raw counts (never from window-dependent anomalies) so
    the anchor stays fixed as the evaluation window slides. Falls back to
    ``expanded[start].bucket`` when no phase has positive pre-run median.
    """
    for position in range(start, end):
        period = _select_phase_period(interval, slots[position])
        if period is None:
            # Too little history for a seasonal opinion; nothing distinguishes
            # the buckets of this run, so the first one is the honest anchor.
            break
        partners = [counts[j] for j in _same_phase_indices(slots, position, period) if j < start]
        if partners and median(partners) > 0:
            return expanded[position].bucket
    # No bucket in the run was ever normally busy — a scope that only emits at
    # phases this run does not cover. Announce it at the start rather than not at
    # all: a missed outage is worse than one reported a few buckets early.
    return expanded[start].bucket


def _sparse_reason(
    anomaly: DetectedAnomaly,
    idx: int,
    profile: SparseProfile,
    counts: Sequence[float],
    slots: Sequence[int],
    profile_before: Callable[[int], SparseProfile | None],
) -> str | None:
    """Why a row on a sparse series is ordinary, or ``None`` to keep it."""
    if anomaly.direction == "spike":
        return USUAL_BURST if anomaly.actual_count <= profile.largest_usual_burst else None
    if not profile.is_empty(counts[idx]):
        return SPARSE_LOW
    run_start = idx
    while run_start > 0 and profile.is_empty(counts[run_start - 1]):
        run_start -= 1
    before_run = profile_before(run_start)
    if (
        before_run is not None
        and before_run.busy_buckets(slots, run_start, idx + 1) <= before_run.longest_usual_empty_run
    ):
        return SPARSE_LOW
    return None


def _spare_ordinary_sparse_points(
    primary: list[DetectedAnomaly],
    counts: Sequence[float],
    slots: Sequence[int],
    *,
    index_by_bucket: Mapping[datetime, int],
    interval: timedelta,
    settings: AnomalyDetectionSettings,
) -> tuple[list[DetectedAnomaly], dict[datetime, str]]:
    """Drop count-shaped per-bucket rows that a sparse series' prior history calls ordinary.

    Evaluates each row against history before it (and empty runs against history
    before the run start) so outages never train the profile. Drops usual empty
    runs, ordinary non-empty lows, and usual bursts; returns ``(kept, reasons)``.
    """
    profiles: dict[int, SparseProfile | None] = {}
    busy_floor = max(settings.min_expected_count, 1.0)

    def profile_before(cut: int) -> SparseProfile | None:
        # Several rows of one pass usually share a cut (the empty run they sit
        # in), and a profile reads the whole history, so compute each once.
        if cut not in profiles:
            period = _select_phase_period(interval, slots[cut])
            profiles[cut] = (
                None
                if period is None
                else sparse_profile(counts, slots, cut=cut, period=period, busy_floor=busy_floor)
            )
        return profiles[cut]

    kept: list[DetectedAnomaly] = []
    reasons: dict[datetime, str] = {}
    for anomaly in primary:
        idx = index_by_bucket[anomaly.bucket]
        profile = profile_before(idx)
        reason = (
            None
            if profile is None
            else _sparse_reason(anomaly, idx, profile, counts, slots, profile_before)
        )
        if reason is None:
            kept.append(anomaly)
        else:
            reasons[anomaly.bucket] = reason
    return kept, reasons


def _merge_anomalies(*anomaly_lists: list[DetectedAnomaly]) -> list[DetectedAnomaly]:
    anomalies_by_bucket: dict[datetime, DetectedAnomaly] = {}
    for anomaly_list in anomaly_lists:
        for anomaly in anomaly_list:
            existing = anomalies_by_bucket.get(anomaly.bucket)
            if existing is None or abs(anomaly.z_score) > abs(existing.z_score):
                anomalies_by_bucket[anomaly.bucket] = anomaly
    return [anomalies_by_bucket[bucket] for bucket in sorted(anomalies_by_bucket)]


# Headroom for the silent-series early exit: deseasonalized STL trend
# (``y - seasonal``) can exceed ``max(counts)`` up to ~2x on deep-trough
# seasonal series, so 2.0 bounds both rolling and trend gates safely.
_SILENT_SERIES_HEADROOM = 2.0


def is_provably_silent(max_count: float, min_expected_count: float) -> bool:
    """Return whether a count series is too quiet to be worth scoring.

    Requires ``2 * max_count < min_expected_count``, so a floor of 0 disables the skip.
    The rolling and trend gates cannot pass under that bound. The re-leveled phase projection
    still can, but the drops it would flag on so quiet a series are noise: that loss is accepted.
    """
    return max_count * _SILENT_SERIES_HEADROOM < min_expected_count


def required_history_buckets(interval: timedelta, settings: AnomalyDetectionSettings) -> int:
    """Buckets to load before ``evaluation_start`` so seasonal phase baselines work.

    Requires ``_MIN_PHASE_CYCLES`` full cycles of the longest seasonal period;
    loading less degrades to the seasonality-blind rolling baseline.
    """
    periods = _PHASE_PERIODS_BY_INTERVAL_SECONDS.get(int(interval.total_seconds()), ())
    seasonal = max(periods) * _MIN_PHASE_CYCLES if periods else 0
    return max(settings.baseline_window_buckets, seasonal)


def _present_series(
    points: list[SeriesPoint],
    *,
    end_exclusive: datetime,
) -> list[SeriesPoint]:
    """Return sorted, deduplicated finite points strictly before ``end_exclusive``.

    Used instead of ``expand_series`` for fractional series where missing
    buckets mean absent data rather than zero. Later points win on duplicates.
    """
    counts_by_bucket = {
        point.bucket: point.count for point in points if point.bucket < end_exclusive
    }
    counts_by_bucket = {
        bucket: count for bucket, count in counts_by_bucket.items() if isfinite(count)
    }
    return [
        SeriesPoint(bucket=bucket, count=counts_by_bucket[bucket])
        for bucket in sorted(counts_by_bucket)
    ]


def _emission_end(
    expanded: list[SeriesPoint],
    *,
    evaluation_end: datetime,
    settling_buckets: int,
) -> datetime:
    """Return the first settling bucket; anomalies at or after it are held back.

    Indexed off the end of ``expanded`` (not the grid clock) so sparse fractional
    series still withhold their newest present bucket(s).
    """
    if settling_buckets <= 0:
        return evaluation_end
    if len(expanded) <= settling_buckets:
        return expanded[0].bucket
    return expanded[-settling_buckets].bucket


def _excursion_free_counts(
    counts: list[float],
    direction: str,
    level_indices: range,
    excursion_at: Callable[[int], DetectedAnomaly | None],
    expected_at: Callable[[list[float], int], float | None],
) -> list[float] | None:
    """Replace opposite-direction excursions in ``level_indices``; ``None`` if there are none.

    Left in, a spike or outage distorts the mean level and its recovery is flagged. Keep
    same-direction ones so the baseline absorbs a real shift. Replace oldest first: a spike's
    early hours would inflate the expectation of its late ones. ``excursion_at`` must return the
    cleaned verdict: raw scores call hours after a spike drops, which hides a second spike.
    """
    cleaned: list[float] | None = None
    for position in level_indices:
        excursion = excursion_at(position)
        if excursion is None or excursion.direction == direction:
            continue
        if cleaned is None:
            cleaned = list(counts)
        expected = expected_at(cleaned, position)
        cleaned[position] = excursion.expected_count if expected is None else expected
    return cleaned


def detect_anomalies(  # noqa: C901, PLR0915
    points: list[SeriesPoint],
    *,
    interval: timedelta,
    evaluation_start: datetime,
    evaluation_end: datetime,
    settings: AnomalyDetectionSettings,
    fill_gaps: bool = True,
    covered_buckets: set[datetime] | None = None,
    settling_buckets: int = 0,
) -> DetectionResult:
    """Run hybrid phase/rolling + STL trend detection over ``[evaluation_start, evaluation_end)``.

    ``fill_gaps=False`` is for fractional series: no zero-fill, magnitude-based stddev floor.
    ``covered_buckets`` excludes uncollected buckets. ``settling_buckets`` keeps the newest N
    buckets in the series but emits nothing for them: rows still arriving look like a drop.
    Callers must not delete stored rows inside ``suppressed_ranges``.
    """
    if fill_gaps:
        expanded = expand_series(
            points,
            interval=interval,
            end_exclusive=evaluation_end,
            covered_buckets=covered_buckets,
        )
    else:
        expanded = _present_series(points, end_exclusive=evaluation_end)
    if not expanded:
        return DetectionResult(anomalies=[])

    emission_end = _emission_end(
        expanded, evaluation_end=evaluation_end, settling_buckets=settling_buckets
    )
    is_count_shaped = fill_gaps
    counts = [point.count for point in expanded]
    # Only a fractional series can be negative (a catalog ``fact`` or ``sql``
    # metric over a signed column). Counts are non-negative and parity ratios
    # lie in [0, 1], so for them the volume gates compare the plain value.
    signed = min(counts) < 0.0
    slots = _grid_slots(expanded, interval)

    # Skip scoring and MSTL fitting when the count series is far under the volume
    # floor. The bound does not hold for fractional series, which can be negative.
    if is_count_shaped and is_provably_silent(max(counts), settings.min_expected_count):
        return DetectionResult(anomalies=[])

    stddev_absolute_floor = 1.0 if is_count_shaped else _fractional_stddev_floor(counts)
    # Apply the Poisson ``sqrt(N)`` floor to both count-shaped per-bucket paths
    # so low-count or flat seasonal MADs do not flag normal counting jitter.
    # Averaged trend uses its relative shift gate; fractional uses magnitude floor.
    per_bucket_kind = "phase" if is_count_shaped else "fractional"
    rolling_kind = "rolling" if is_count_shaped else "fractional"

    def per_bucket_baseline(series: list[float], idx: int) -> tuple[_Baseline | None, str]:
        period = _select_phase_period(interval, slots[idx])
        if period is not None:
            phase = _phase_baseline_at(
                series,
                slots,
                idx,
                period,
                settings,
                level_window=_phase_level_window(interval, period),
                stddev_absolute_floor=stddev_absolute_floor,
                poisson=is_count_shaped,
                signed=signed,
            )
            return phase, per_bucket_kind
        rolling = _rolling_baseline_at(
            series,
            idx,
            settings,
            stddev_absolute_floor=stddev_absolute_floor,
            poisson=is_count_shaped,
            signed=signed,
        )
        return rolling, rolling_kind

    def per_bucket_level_indices(idx: int) -> range:
        """The buckets whose values set the level ``idx`` is judged against."""
        period = _select_phase_period(interval, slots[idx])
        if period is None:
            return range(max(0, idx - settings.baseline_window_buckets), idx)
        level_window = _phase_level_window(interval, period)
        return range(bisect_left(slots, slots[idx] - level_window), idx)

    def expected_at(series: list[float], idx: int) -> float | None:
        baseline, _kind = per_bucket_baseline(series, idx)
        return None if baseline is None else baseline.expected_count

    def raw_judgement(idx: int) -> _Judgement:
        """How the per-bucket path scores ``idx`` on the series as observed."""
        baseline, kind = per_bucket_baseline(counts, idx)
        if baseline is None or (not is_count_shaped and _continues_monotonic_trend(counts, idx)):
            return _Judgement(baseline, kind, None)
        point = expanded[idx]
        return _Judgement(
            baseline, kind, _score_against_baseline(point, baseline, settings, kind=kind)
        )

    raw_judgements: dict[int, _Judgement] = {}
    judgements: dict[int, _Judgement] = {}

    def raw_anomaly_at(idx: int) -> DetectedAnomaly | None:
        if idx not in raw_judgements:
            raw_judgements[idx] = raw_judgement(idx)
        return raw_judgements[idx].anomaly

    def excursion_at(idx: int) -> DetectedAnomaly | None:
        judgement = judgements.get(idx)
        return None if judgement is None else judgement.anomaly

    def judged_at(target: int) -> _Judgement:
        """Memoized excursion-cleaned per-bucket verdict for ``target``.

        Each flagged bucket is rescored on ``_excursion_free_counts`` after the flagged
        buckets it depends on. Uses an explicit stack, not recursion: a chain of flagged
        buckets can run back through the whole history.
        """
        stack = [target]
        while stack:
            idx = stack[-1]
            if idx in judgements:
                stack.pop()
                continue
            raw_anomaly_at(idx)
            judgement = raw_judgements[idx]
            if judgement.anomaly is None:
                judgements[idx] = judgement
                stack.pop()
                continue
            level_indices = per_bucket_level_indices(idx)
            pending = [
                position
                for position in level_indices
                if position not in judgements and raw_anomaly_at(position) is not None
            ]
            if pending:
                stack.extend(pending)
                continue
            cleaned = _excursion_free_counts(
                counts,
                judgement.anomaly.direction,
                level_indices,
                excursion_at,
                expected_at,
            )
            if cleaned is not None:
                rescored, kind = per_bucket_baseline(cleaned, idx)
                judgement = _Judgement(
                    rescored,
                    kind,
                    None
                    if rescored is None
                    else _score_against_baseline(expanded[idx], rescored, settings, kind=kind),
                )
            judgements[idx] = judgement
            stack.pop()
        return judgements[target]

    @cache
    def small_drop(i: int) -> DetectedAnomaly | None:
        return _small_count_drop(expanded, counts, slots, i, settings)

    hourly_counts = is_count_shaped and interval == timedelta(hours=1)
    deficits: list[DetectedAnomaly] = []
    primary: list[DetectedAnomaly] = []
    baselines: list[BaselinePoint] = []
    has_phase_period = False

    for idx, point in enumerate(expanded):
        if point.bucket < evaluation_start or point.bucket >= emission_end:
            continue

        # Fractional series: a bucket riding a smooth sustained ramp is a trend,
        # not a point anomaly — defer it to the trend-shift path instead of
        # flagging every rung.
        if not is_count_shaped and _continues_monotonic_trend(counts, idx):
            has_phase_period = (
                has_phase_period or _select_phase_period(interval, slots[idx]) is not None
            )
            continue

        if _select_phase_period(interval, slots[idx]) is not None:
            has_phase_period = True
        # A bucket judged against a level that a recent excursion the OTHER way
        # pulled is judged again against the level without it; see
        # ``_excursion_free_counts``.
        baseline, kind, anomaly = judged_at(idx)
        if hourly_counts and anomaly is None and point.count == 0:
            run = _silent_run_baseline(counts, slots, idx, settings)
            if run is not None:
                candidate = _score_against_baseline(point, run, settings, kind="phase")
                if candidate is not None:
                    baseline, anomaly = run, candidate
        if baseline is None:
            continue

        if hourly_counts and settings.min_expected_count < _SMALL_HOURLY_RATE and anomaly is None:
            drop = small_drop(idx)
            # Use history outside the evaluation window too. Otherwise the
            # same sustained drop is re-announced as the window advances.
            if drop and not any(small_drop(i) for i in range(idx - _DEFICIT_HOURS, idx)):
                deficits.append(drop)
        # Kept for every scored bucket, flagged or not. A NaN
        # or infinite band cannot be drawn and is not stored.
        if isfinite(baseline.expected_count) and isfinite(baseline.effective_stddev):
            baselines.append(
                BaselinePoint(
                    bucket=point.bucket,
                    expected_count=baseline.expected_count,
                    effective_stddev=baseline.effective_stddev,
                )
            )
        if anomaly is not None:
            primary.append(anomaly)

    if is_count_shaped and primary:
        # A sparse, bursty series (empty in many normally-busy buckets, bursts
        # of hundreds otherwise) makes the phase baseline flag its ordinary
        # empty buckets and bursts every day. Its own history says which of
        # those rows are ordinary; they are dropped here, before the trend and
        # outage passes see them, and their baseline says why.
        primary, unflagged = _spare_ordinary_sparse_points(
            primary,
            counts,
            slots,
            index_by_bucket={point.bucket: index for index, point in enumerate(expanded)},
            interval=interval,
            settings=settings,
        )
        if unflagged:
            baselines = [
                replace(baseline, unflagged_reason=unflagged[baseline.bucket])
                if baseline.bucket in unflagged
                else baseline
                for baseline in baselines
            ]

    components = _fit_components(counts, interval=interval) if has_phase_period else None
    if components is None:
        merged = _merge_anomalies(primary)
    else:
        trend = _detect_trend_shift(
            expanded,
            components,
            evaluation_start=evaluation_start,
            settings=settings,
            interval=interval,
            stddev_absolute_floor=stddev_absolute_floor,
            signed=signed,
            poisson=is_count_shaped,
            emission_end=emission_end,
        )
        # Drop same-direction per-bucket rows explained by an owned trend run so
        # one level change is not re-announced each bucket; keep opposite-direction
        # rows and unexplained spikes/drops (``_explained_by_shift``).
        settled_primary = [
            anomaly
            for anomaly in primary
            if trend.shift_directions.get(anomaly.bucket) != anomaly.direction
            or not _explained_by_shift(anomaly, trend.shift_sizes.get(anomaly.bucket), settings)
        ]
        merged = _merge_anomalies(settled_primary, trend.anomalies)

    if not is_count_shaped:
        return DetectionResult(
            anomalies=merged, baselines=_drawable_baselines(baselines, primary, merged)
        )
    if deficits:
        # A downward trend already owns its run even once its anchor has
        # left the evaluation window.
        if components is not None:
            deficits = [d for d in deficits if trend.shift_directions.get(d.bucket) != "drop"]
        merged = _merge_anomalies(merged, deficits)
    collapsed, suppressed_ranges = _collapse_outage_runs(
        merged,
        expanded,
        slots=slots,
        interval=interval,
        evaluation_start=evaluation_start,
    )
    return DetectionResult(
        anomalies=collapsed,
        suppressed_ranges=suppressed_ranges,
        baselines=_drawable_baselines(baselines, primary, collapsed),
    )


def _drawable_baselines(
    baselines: Sequence[BaselinePoint],
    primary: Sequence[DetectedAnomaly],
    emitted: Sequence[DetectedAnomaly],
) -> tuple[BaselinePoint, ...]:
    """Withhold baselines whose per-bucket anomaly was folded into a trend or outage row.

    Such a bucket sits outside its band but has no row of its own, so drawing the
    band would contradict the stored rows. Buckets with an ``unflagged_reason`` keep
    their band: they are outside it on purpose, and the reason is shown.
    """
    emitted_buckets = {anomaly.bucket for anomaly in emitted}
    silenced = {anomaly.bucket for anomaly in primary} - emitted_buckets
    if not silenced:
        return tuple(baselines)
    return tuple(point for point in baselines if point.bucket not in silenced)


def forecast_next_buckets(
    points: list[SeriesPoint],
    *,
    interval: timedelta,
    horizon: int = 1,
) -> list[ForecastPoint]:
    """Extrapolate ``horizon`` future buckets using a fresh STL/MSTL fit.

    Calls ``STL``/``MSTL`` directly (no ``_fit_components_cached``), projects
    slope over the last surviving period plus latest seasonal cycle, and uses
    robust residual scale for ``stddev``. Returns ``[]`` on insufficient history.
    """
    if not points or horizon < 1:
        return []

    # A NaN/inf point would turn the whole STL fit into NaN.
    sorted_points = sorted(
        (point for point in points if isfinite(point.count)), key=lambda point: point.bucket
    )
    if not sorted_points:
        return []
    last_bucket = sorted_points[-1].bucket
    counts = [point.count for point in sorted_points]

    periods = _select_seasonal_periods(interval, len(counts))
    if not periods:
        return []

    values = np.asarray(counts, dtype=float)

    try:
        if len(periods) == 1:
            stl_result = STL(values, period=periods[0], robust=True).fit()
            seasonal_columns = np.asarray(stl_result.seasonal, dtype=float)[:, np.newaxis]
            trend = np.asarray(stl_result.trend, dtype=float)
            residuals = np.asarray(stl_result.resid, dtype=float)
        else:
            mstl_result = MSTL(values, periods=periods, stl_kwargs={"robust": True}).fit()
            seasonal_raw = np.asarray(mstl_result.seasonal, dtype=float)
            seasonal_columns = (
                seasonal_raw[:, np.newaxis] if seasonal_raw.ndim == 1 else seasonal_raw
            )
            trend = np.asarray(mstl_result.trend, dtype=float)
            residuals = np.asarray(mstl_result.resid, dtype=float)
    except Exception:  # noqa: BLE001
        return []

    # MSTL silently drops periods whose length exceeds half the series, so the
    # column count can be smaller than `periods`. The remaining columns line
    # up with the shortest periods we passed in (which matches the ascending
    # order of `_SEASONAL_PERIODS_BY_INTERVAL_SECONDS`).
    effective_periods = periods[: seasonal_columns.shape[1]]
    if not effective_periods:
        return []

    # Slope from the longest surviving period back to "now" — captures the
    # actual direction of the trend instead of bouncing on a 2-point delta.
    window = min(len(trend), max(effective_periods))
    last_trend = float(trend[-1])
    slope = (last_trend - float(trend[-window])) / (window - 1) if window >= 2 else 0.0

    stddev = _robust_scale(residuals.tolist())
    series_length = len(counts)

    forecasts: list[ForecastPoint] = []
    for step in range(1, horizon + 1):
        trend_future = last_trend + slope * step
        seasonal_future = 0.0
        for col, period in enumerate(effective_periods):
            # The same phase as the future bucket, taken from the LATEST cycle
            # rather than the first one: STL's seasonal component drifts over
            # the window, so a first-cycle lookup (``future_index % period``)
            # replays a stale amplitude.
            same_phase_index = series_length - period + ((step - 1) % period)
            seasonal_future += float(seasonal_columns[same_phase_index, col])
        expected = max(trend_future + seasonal_future, 0.0)
        forecasts.append(
            ForecastPoint(
                bucket=last_bucket + interval * step,
                expected_count=expected,
                stddev=stddev,
            )
        )
    return forecasts
