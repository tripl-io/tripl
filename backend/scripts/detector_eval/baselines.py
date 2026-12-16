"""Fixed causal reference models for comparing the detector on identical targets."""

from math import sqrt
from statistics import fmean, median

from .cases import Case

_SIGMA = 4.0
_MIN_HISTORY = 7
_WINDOW = 14
_MAD_TO_SIGMA = 1.4826


def _alert(value: float, center: float, spread: float, fractional: bool) -> bool:
    # Preserve sub-unit sensitivity for continuous values and Poisson noise for counts.
    floor = max(1e-9, 0.04 * abs(center)) if fractional else max(1.0, sqrt(abs(center)))
    return abs(value - center) >= _SIGMA * max(floor, spread)


def _rolling(case: Case, index: int, min_expected_count: int = 0) -> bool:
    if index < _MIN_HISTORY:
        return False
    history = case.values[max(0, index - _WINDOW) : index]
    center = fmean(history)
    spread = sqrt(fmean((v - center) ** 2 for v in history))
    if not case.fractional and center < min_expected_count:
        return False
    return _alert(case.values[index], center, spread, case.fractional)


def _seasonal(
    case: Case, index: int, fallback: bool, *, weekly: bool = False, min_expected_count: int = 0
) -> bool:
    day, remainder = divmod(86400, case.seconds)
    if remainder or index < 3 * day:
        return fallback
    period = 7 * day if weekly and index >= 21 * day else day
    history = case.values[max(index - 7 * period, index % period) : index : period]
    center = median(history)
    spread = _MAD_TO_SIGMA * median(abs(v - center) for v in history)
    if not case.fractional and center < min_expected_count:
        return False
    return _alert(case.values[index], center, spread, case.fractional)


def baselines(cases: list[Case], *, min_expected_count: int = 0) -> dict[str, list[bool]]:
    """Match the worker's case order and ascending labelled indices within each case."""
    rolling = []
    seasonal = []
    weekly = []
    for case in cases:
        for index in sorted(case.labels):
            alert = _rolling(case, index, min_expected_count)
            rolling.append(alert)
            seasonal.append(_seasonal(case, index, alert, min_expected_count=min_expected_count))
            weekly.append(
                _seasonal(case, index, alert, weekly=True, min_expected_count=min_expected_count)
            )
    return {"rolling_z": rolling, "seasonal_mad": seasonal, "weekly_mad": weekly}
