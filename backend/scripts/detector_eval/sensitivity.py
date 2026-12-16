"""Screen hourly phase noise and six-hour deficits separately, without fitting STL."""

import argparse
from collections import Counter
from pathlib import Path

from tripl.alert_confirmation import weekly_noise
from tripl.core.analyzers import anomaly_detector as detector

from .hourly import write_json
from .independent import FAULTS, STEP, H, W, change, synthetic

SCENARIOS = {**FAULTS, "half6": (0.5,) * 6, "quarter6": (0.25,) * 6}


def noise_bands(
    xs: tuple[float, ...], i: int, expected: float, spread: float, gate: int
) -> tuple[float, float]:
    """Two offline candidates. One pools weekly differences, one also requires repeated tails."""
    if expected <= 0 or 4 * spread >= expected / 2:
        return spread, spread
    pooled = min(weekly_noise(lambda lag: xs[i - lag], expected, gate), expected / 8)
    daily = sorted(xs[i - lag] for lag in range(24, 337, 24))
    supported = min(pooled, (expected - daily[1]) / 4, (daily[-2] - expected) / 4)
    return max(spread, pooled), max(spread, supported)


def screen(profile: str, seed: int) -> dict[str, dict[str, bool]]:
    _, start, values, gate = synthetic(profile, seed)
    settings = detector.AnomalyDetectionSettings(14, 7, 4.0, gate)
    points = [detector.SeriesPoint(start + j * STEP, v) for j, v in enumerate(values)]

    def score(xs: tuple[float, ...], n: int) -> dict[str, set[int]]:
        hits: dict[str, set[int]] = {k: set() for k in ("phase", "pooled", "supported", "deficit")}
        for i in range(H, H + n):
            history = list(xs[i - 531 : i + 1])
            b = detector._phase_baseline_at(
                history, range(len(history)), 531, 168, settings, level_window=24, poisson=True
            )
            if b is None:
                continue
            spreads = (
                b.effective_stddev,
                *noise_bands(xs, i, b.expected_count, b.effective_stddev, gate),
            )
            for k, spread in zip(("phase", "pooled", "supported"), spreads, strict=True):
                if abs(xs[i] - b.expected_count) >= 4 * spread:
                    hits[k].add(i)
            if gate < 16 and detector._small_count_drop(points, xs, range(len(xs)), i, settings):
                hits["deficit"].add(i)
        return hits

    clean = score(values, W)
    out = {"control": {k: bool(v) for k, v in clean.items()}}
    for name, factors in SCENARIOS.items():
        altered = score(change(values, factors), len(factors))
        out[name] = {k: bool(v - clean[k]) for k, v in altered.items()}
    return out


def evaluate(first: int, size: int) -> dict[str, dict[str, Counter[str]]]:
    result = {}
    for profile in ("noisy", "low", "weekly"):
        totals: dict[str, Counter[str]] = {}
        for seed in range(first, first + size):
            for name, hits in screen(profile, seed).items():
                counter = totals.setdefault(name, Counter())
                for k, hit in hits.items():
                    counter[k] += int(hit)
                    counter[k + "_lost"] += int(hits["phase"] and not hit)
                    counter[k + "_gained"] += int(hit and not hits["phase"])
        result[profile] = totals
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--first", type=int, default=2000)
    parser.add_argument("--size", type=int, default=512)
    args = parser.parse_args()
    write_json(
        args.output,
        dict(first=args.first, size=args.size, profiles=evaluate(args.first, args.size)),
    )
