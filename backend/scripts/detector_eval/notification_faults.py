"""Measure incremental drop notifications on paired UCI bike rental windows."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from tripl.alert_confirmation import HOUR, IMMEDIATE, NEXT_HOUR, UNCONFIRMED
from tripl.core.analyzers.anomaly_detector import SeriesPoint

from .hourly import write_json
from .independent import H, Task, W, bikes, change
from .notification_replay import scan

FAULTS = {"short": (0.7,), "partial": (0.7,) * 3, "half": (0.5,) * 3, "outage": (0.0,) * 6}
type Hits = tuple[set[int], set[int]]


def compare(control: Hits, injected: Hits, duration: int) -> Counter[str]:
    """Cancel same-hour background hits independently under each policy."""
    raw, confirmed = (test - ref for ref, test in zip(control, injected, strict=True))
    a = sorted(i for i in raw if i < duration)
    b = sorted(i for i in confirmed if i < duration)
    return Counter(
        n=1,
        before=int(bool(a)),
        after=int(bool(b)),
        lost=int(bool(a and not b)),
        gain=int(bool(b and not a)),
        delayed=int(bool(a and b and b[0] > a[0])),
        late=int(bool(a and not b and duration in confirmed)),
    )


def trial(args: tuple[Task, str, bool]) -> Counter[str]:
    (_, start, xs, gate), scenario, full = args
    factors = FAULTS[scenario]
    duration = len(factors)

    def test(values: tuple[float, ...]) -> Hits:
        pts = [SeriesPoint(start + i * HOUR, x) for i, x in enumerate(values)]
        before: set[int] = set()
        after: set[int] = set()
        # Two trailing samples must remain available for the settling delay.
        for j in range(min(duration + 1, W)):
            timing, delta = scan(pts, H + j, gate, full)
            if delta < 0:
                if timing in (IMMEDIATE, UNCONFIRMED):
                    before.add(j)
                if timing in (IMMEDIATE, NEXT_HOUR):
                    after.add(j)
        return before, after

    return compare(test(xs), test(change(xs, factors)), duration)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--scenario", choices=FAULTS, default="partial")
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--fast", action="store_true", help="omit MSTL for screening")
    args = parser.parse_args()
    tasks = bikes(args.archive)
    if not tasks:
        raise ValueError("no complete windows")
    totals: Counter[str] = Counter()
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        for c in pool.map(trial, [(t, args.scenario, not args.fast) for t in tasks]):
            totals.update(c)
    write_json(
        args.output, {"scenario": args.scenario, "full": not args.fast, "counts": dict(totals)}
    )


if __name__ == "__main__":
    main()
