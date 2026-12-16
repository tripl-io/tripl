"""Offline prototype of a single negative-binomial hourly count model.

One idea, no special cases. For every hour t we expect the median of the same
hour of the week over the previous four weeks (falling back to the same hour of
the day over the previous seven days when fewer than two weekly values exist).
Only data before t is ever used.

Counts are noisier than Poisson, so each series gets one dispersion value
alpha, estimated from the previous 28 days of residuals (x - expected) with
the method of moments. The 2% largest squared residuals are dropped first, so
past outages and spikes do not inflate the noise estimate. The negative
binomial variance of an hour is then expected + alpha * expected**2.

Evidence is the standardized total over the last w hours, for w in 1, 3, 6
and 24: z_w = (sum x - sum expected) / sqrt(sum expected + alpha * sum
expected**2). The score at t is the z with the largest absolute value, sign
kept. One threshold applies to every window. Windows whose expected total is
below one event are skipped. An episode stays open while the score is above
the threshold, so it alerts once, at its first hour.
"""

from collections.abc import Sequence
from math import sqrt
from statistics import median

import numpy as np

WINDOWS = (1, 3, 6, 24)
WEEK, DAY = 168, 24
HISTORY = 28 * DAY
TRIM = 0.02


def expected(xs: Sequence[float]) -> np.ndarray:
    """Expected count per hour from earlier data only; NaN where none exists."""
    mu = np.full(len(xs), np.nan)
    for t in range(len(xs)):
        weekly = [xs[t - k * WEEK] for k in range(1, 5) if t - k * WEEK >= 0]
        daily = [xs[t - k * DAY] for k in range(1, 8) if t - k * DAY >= 0]
        values = weekly if len(weekly) >= 2 else daily
        if values:
            mu[t] = median(values)
    return mu


def dispersion(xs: np.ndarray, mu: np.ndarray, t: int) -> float | None:
    """Robust method-of-moments alpha from the 28 days before hour t."""
    lo = max(0, t - HISTORY)
    m, r2 = mu[lo:t], (xs[lo:t] - mu[lo:t]) ** 2
    ok = np.isfinite(m)
    m, r2 = m[ok], r2[ok]
    if len(m) < 2 * DAY:
        return None
    keep = np.argsort(r2)[: int(len(m) * (1 - TRIM))]
    m, r2 = m[keep], r2[keep]
    if m.mean() <= 0:
        return None
    return max(0.0, float((r2.mean() - m.mean()) / (m**2).mean()))


def score_at(xs: np.ndarray, mu: np.ndarray, alpha: float, t: int) -> float:
    """Signed z of the most surprising window ending at hour t (0 if none)."""
    best = 0.0
    for w in WINDOWS:
        window = mu[t - w + 1 : t + 1]
        if t - w + 1 < 0 or not np.isfinite(window).all() or window.sum() < 1:
            continue
        z = (xs[t - w + 1 : t + 1].sum() - window.sum()) / sqrt(
            window.sum() + alpha * (window**2).sum()
        )
        if abs(z) > abs(best):
            best = float(z)
    return best


def scores(values: Sequence[float], start: int, stop: int) -> list[float]:
    """Score hours start..stop-1 of a series, each using only earlier data."""
    xs, mu = np.asarray(values, dtype=float), expected(values)
    out = []
    for t in range(start, stop):
        alpha = dispersion(xs, mu, t)
        out.append(0.0 if alpha is None else score_at(xs, mu, alpha, t))
    return out


def starts(series: Sequence[float], threshold: float) -> list[bool]:
    """Episode starts. The first value only sets whether an episode is open."""
    flags = [abs(s) > threshold for s in series]
    return [f and not p for p, f in zip(flags, flags[1:], strict=False)]
