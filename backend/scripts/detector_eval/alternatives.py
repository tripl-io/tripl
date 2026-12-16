"""Fixed hourly challengers. All statistics used for scoring precede the target."""

from math import sqrt
from statistics import fmean

from .baselines import _rolling
from .cases import Case


def tally(flags: list[bool]) -> int:
    return sum(hit and (i == 0 or not flags[i - 1]) for i, hit in enumerate(flags))


def _scale(center: float, spread: float, fractional: bool) -> float:
    floor = max(1e-9, 0.04 * abs(center)) if fractional else max(1.0, sqrt(abs(center)))
    return max(spread, floor)


def _seasonal(case: Case, i: int) -> tuple[float, float]:
    period = 24 if i >= 72 else 1
    n = 7 if period == 24 else 14
    history = case.values[max(i % period, i - n * period) : i : period]
    center = fmean(history)
    return center, _scale(center, sqrt(fmean((v - center) ** 2 for v in history)), case.fractional)


def predict(case: Case, mec: int) -> dict[str, list[bool]]:
    if case.seconds != 3600 or not case.labels or min(case.labels) < 7:
        raise ValueError("need hourly targets with seven earlier points")
    xs = case.values
    result: dict[str, list[bool]] = {k: [] for k in ("rolling_z", "cusum", "ewma", "holt_winters")}
    up = down = ew = 0.0
    # Warm the controls with four weeks before the first scored hour.
    start = max(0, min(case.labels) - 672)
    level = fmean(xs[start : start + 24]) if len(xs) - start >= 24 else 0.0
    season = [v - level for v in xs[start : start + 24]]
    trend = variance = 0.0
    for i in range(start + 7, max(case.labels) + 1):
        center, scale = _seasonal(case, i)
        enabled = case.fractional or center >= mec
        z = (xs[i] - center) / scale if enabled else 0.0
        up = max(0.0, up + z - 0.5) if enabled else 0.0
        down = max(0.0, down - z - 0.5) if enabled else 0.0
        ew = 0.8 * ew + 0.2 * z if enabled else 0.0
        crossing = max(up, down) >= 5
        if crossing:
            up = down = 0.0
        rolling = _rolling(case, i, mec)
        hw = rolling
        if i >= start + 24:
            slot = (i - start) % 24
            forecast = level + trend + season[slot]
            error = xs[i] - forecast
            hw = (case.fractional or forecast >= mec) and abs(error) >= 4 * _scale(
                forecast, sqrt(variance), case.fractional
            )
            variance = 0.9 * variance + 0.1 * error**2
            updated = level + trend + 0.2 * error
            trend = 0.95 * trend + 0.05 * (updated - level)
            season[slot] = 0.9 * season[slot] + 0.1 * (xs[i] - updated)
            level = updated
        if i in case.labels:
            result["rolling_z"].append(rolling)
            result["cusum"].append(crossing)
            result["ewma"].append(abs(ew) >= 3 * sqrt(0.2 / 1.8))
            result["holt_winters"].append(hw)
    return result
