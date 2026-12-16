"""Offline, causal confirmation for hourly count alerts. No production writes."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tripl.core.analyzers import anomaly_detector as detector

from .hourly import write_json
from .independent import STEP, H, Task, W, bikes, change, synthetic
from .sensitivity import SCENARIOS, noise_bands


@dataclass(frozen=True)
class Evidence:
    direction: int = 0
    support: int = 0
    strong: bool = False


def decide(support: int, pending: int, current: Evidence) -> tuple[int, int]:
    """Only a live, same-direction neighbour can confirm a moderate alert."""
    if current.direction and (current.strong or support == current.direction):
        return current.direction, 0
    if pending and pending == current.support:
        return pending, 0
    return 0, current.direction


def observe(task: Task, xs: tuple[float, ...], i: int, full: bool) -> Evidence:
    _, start, _, gate = task
    settings = detector.AnomalyDetectionSettings(14, 7, 4.0, gate)
    history = list(xs[i - 531 : i + 1])
    direction = 0
    if full:
        # Match the 534-hour replay, with two newest buckets withheld.
        points = [detector.SeriesPoint(start + STEP * j, xs[j]) for j in range(i - 531, i + 3)]
        end = start + STEP * (i + 3)
        result = detector.detect_anomalies(
            points,
            interval=STEP,
            evaluation_start=end - 30 * STEP,
            evaluation_end=end,
            settings=settings,
            settling_buckets=2,
        )
        bucket = start + STEP * i
        row = next((a for a in result.anomalies if a.bucket == bucket), None)
        if row:
            direction = 1 if row.direction == "spike" else -1
            if row.kind != "phase":
                return Evidence(direction, direction, True)
        b = next((v for v in result.baselines if v.bucket == bucket), None)
        if b is None or b.unflagged_reason:
            return Evidence(direction, direction, bool(direction))
        mean, sd = b.expected_count, b.effective_stddev
    else:
        phase = detector._phase_baseline_at(
            history, range(len(history)), 531, 168, settings, level_window=24, poisson=True
        )
        if phase is None:
            return Evidence()
        mean, sd = phase.expected_count, phase.effective_stddev
        if abs(xs[i] - mean) >= 4 * sd:
            direction = 1 if xs[i] > mean else -1
    delta = xs[i] - mean
    support = (1 if delta > 0 else -1) if abs(delta) >= 2 * sd else 0
    strong = False
    if direction:
        pooled, _ = noise_bands(xs, i, mean, sd, gate)
        strong = abs(delta) >= min(mean / 2, 4 * pooled)
    return Evidence(direction, support, strong)


def paired(task: Task, full: bool) -> dict[str, dict[str, list[int]]]:
    xs = task[2]
    # Count only alerts originating in the measured window. The preceding
    # phase can support an alert but cannot start one inside the window.
    first = observe(task, xs, H - 1, False)

    def run(values: tuple[float, ...], n: int) -> list[tuple[int, int]]:
        support = first.support
        pending = 0
        result = []
        for i in range(H, H + n):
            now = observe(task, values, i, full)
            alert, pending = decide(support, pending, now)
            result.append((now.direction, alert))
            support = now.support
        return result

    clean = run(xs, W)
    models = ("original", "confirmed")
    result = {
        "control": {k: [j for j, v in enumerate(clean) if v[m]] for m, k in enumerate(models)}
    }
    for key, factors in SCENARIOS.items():
        if full and key not in ("partial", "drop"):
            continue
        sign = -1 if factors[0] < 1 else 1
        altered = run(change(xs, factors), len(factors))
        result[key] = {
            k: [j for j, v in enumerate(altered) if v[m] == sign and clean[j][m] != sign]
            for m, k in enumerate(models)
        }
    return result


def summarize(rows: list[dict[str, dict[str, list[int]]]]) -> dict[str, Counter[str]]:
    totals: dict[str, Counter[str]] = {}
    for row in rows:
        for scenario, models in row.items():
            a, b = models["original"], models["confirmed"]
            c = totals.setdefault(scenario, Counter())
            c.update(
                n=1,
                original=int(bool(a)),
                confirmed=int(bool(b)),
                lost=int(bool(a and not b)),
                gained=int(bool(b and not a)),
                delayed=int(bool(a and b and b[0] > a[0])),
                earlier=int(bool(a and b and b[0] < a[0])),
                shared=int(bool(a and b)),
            )
    return totals


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--bikes", type=Path)
    args = parser.parse_args()
    size = 12 if args.full else 512
    first = 5000 if args.full else 4000
    groups: dict[str, list[Task]] = {
        p: [synthetic(p, j) for j in range(first, first + size)]
        for p in (("noisy",) if args.full else ("noisy", "weekly", "low"))
    }
    if args.bikes:
        groups["bike"] = bikes(args.bikes)
    report: dict[str, Any] = {"full": args.full, "first": first}
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        for profile, tasks in groups.items():
            results = list(pool.map(paired, tasks, [args.full] * len(tasks)))
            report[profile] = summarize(results)
            write_json(args.output, report)
            print(profile, len(tasks), flush=True)


if __name__ == "__main__":
    main()
