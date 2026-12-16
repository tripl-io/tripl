"""Hourly challengers with dev-only calibration against a common episode budget."""

from collections.abc import Iterator
from math import sqrt
from statistics import fmean
from typing import NamedTuple

from .alternatives import _scale, _seasonal
from .cases import Case
from .episodes import score_episodes

MODELS = ("rolling_z", "holt_winters", "cusum", "hybrid")


class Point(NamedTuple):
    rolling: float
    hw: float
    seasonal: float
    outage: bool
    target: bool


def residuals(case: Case, mec: int) -> Iterator[Point]:
    """Compute one-step errors. Targets and warm-up share a single chronological state."""
    if case.seconds != 3600 or not case.labels or min(case.labels) < 7:
        raise ValueError("need hourly targets with seven earlier points")
    xs = case.values
    start = max(0, min(case.labels) - 672)
    level = trend = variance = 0.0
    season: list[float] = []

    for i in range(start + 7, max(case.labels) + 1):
        value = xs[i]

        def z(center: float, spread: float, value: float = value) -> float:
            if not case.fractional and center < mec:
                return 0.0
            return (value - center) / _scale(center, spread, case.fractional)

        history = xs[max(0, i - 14) : i]
        mean = fmean(history)
        rolling = z(mean, sqrt(fmean((v - mean) ** 2 for v in history)))
        hw = rolling
        if i >= start + 24:
            if not season:
                level = fmean(xs[start:i])
                season = [v - level for v in xs[start:i]]
            slot = (i - start) % 24
            forecast = level + trend + season[slot]
            error = value - forecast
            hw = z(forecast, sqrt(variance))
            variance = 0.9 * variance + 0.1 * error**2
            updated = level + trend + 0.2 * error
            trend = 0.95 * trend + 0.05 * (updated - level)
            season[slot] = 0.9 * season[slot] + 0.1 * (value - updated)
            level = updated
        outage = (
            not case.fractional
            and i >= 25
            and value == xs[i - 1] == 0
            and min(xs[i - 25 : i - 1]) > 0
            and fmean(xs[i - 25 : i - 1]) >= mec
        )
        yield Point(rolling, hw, z(*_seasonal(case, i)), outage, i in case.labels)


def detect(points: list[Point], model: str, threshold: float) -> list[bool]:
    if model not in MODELS or threshold <= 0:
        raise ValueError("invalid model or threshold")
    up = down = 0.0
    flags = []
    for p in points:
        if model in ("cusum", "hybrid"):
            error = p.seasonal if model == "cusum" else p.hw
            up = max(0.0, up + error - 0.5)
            down = max(0.0, down - error - 0.5)
            hit = max(up, down) >= 1.25 * threshold
            if hit:
                up = down = 0.0
            if model == "hybrid":
                hit = hit or abs(p.hw) >= threshold or p.outage
        else:
            hit = abs(p.hw if model == "holt_winters" else p.rolling) >= threshold
        if p.target:
            flags.append(hit)
    return flags


def calibrate(
    cases: list[Case], points: list[list[Point]], model: str, caps: list[int]
) -> list[float | None]:
    """Use only the unmatched count, never recall. Avoid assuming monotonic episode counts."""
    if len(cases) != len(points):
        raise ValueError("series mismatch")
    best: list[tuple[int, float] | None] = [None] * len(caps)
    for t in [i / 10 for i in range(10, 81)] + [9.0, 10.0, 12.0, 16.0, 24.0, 32.0, 64.0]:
        flags = [v for series in points for v in detect(series, model, t)]
        fp = score_episodes(cases, flags)[0]["fp"]
        for j, cap in enumerate(caps):
            previous = best[j]
            if fp <= cap and (previous is None or (fp, t) > previous):
                best[j] = (fp, t)
    return [v[1] if v else None for v in best]
