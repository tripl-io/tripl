"""Replay notification eligibility at cached hourly point hits, without sending.

The archive already includes MSTL's decision at each head, but not the bands
or the next scan's revision of that hit. Rebuild the bands without refitting
MSTL. Recheck ambiguous neighbours with --audit. No alert rules are exported.
"""

import argparse
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from tripl.alert_confirmation import HOUR, IMMEDIATE, NEXT_HOUR, UNCONFIRMED, notification_timings
from tripl.core.analyzers import anomaly_detector as d

from .hourly import verify, write_json
from .rescore import run

type Points = list[d.SeriesPoint]


def scan(points: Points, i: int, gate: int, full: bool) -> tuple[str, float]:
    """Time of the original hit at i, with two newest points still settling."""
    end = i + 3
    window = points[max(0, end - 534) : end]
    until = points[i].bucket + 3 * HOUR
    settings = d.AnomalyDetectionSettings(14, 7, 4, gate)

    def score() -> d.DetectionResult:
        return d.detect_anomalies(
            window,
            interval=HOUR,
            evaluation_start=until - 30 * HOUR,
            evaluation_end=until,
            settings=settings,
            settling_buckets=2,
        )

    if full:
        result = score()
    else:
        with patch.object(d, "_fit_components", lambda *args, **kwargs: None):
            result = score()
    timings = notification_timings(window, result, HOUR, settings)
    for lag in (0, 1):
        t = points[i - lag].bucket
        for row in result.anomalies:
            if row.bucket != t:
                continue
            timing = timings.get(t, IMMEDIATE)
            if lag and timing != NEXT_HOUR:
                break
            return timing, (row.actual_count - row.expected_count) / max(1, row.expected_count)
    return "none", 0.0


def cooldown(hours: list[int], gap: int) -> list[int]:
    """One scope, all directions enabled, successful delivery on every send."""
    sent: list[int] = []
    for hour in hours:
        if not sent or hour - sent[-1] >= gap:
            sent.append(hour)
    return sent


def counts(events: dict[int, str], last: int | None = None) -> Counter[str]:
    original = sorted(events)
    confirmed = sorted(
        i + int(events[i] == NEXT_HOUR) for i in original if events[i] in (IMMEDIATE, NEXT_HOUR)
    )
    c = Counter(events.values())
    c.update(
        heads=len(original),
        eligible=len(confirmed),
        affected=int(original != confirmed),
        silenced=int(bool(original) and not confirmed),
    )
    for gap in (1, 6, 24):
        before, after = cooldown(original, gap), cooldown(confirmed, gap)
        c[f"before{gap}"] = len(before)
        c[f"after{gap}"] = len(after)
        c[f"common{gap}"] = len(set(before) & set(after))
    for i in original:
        if i - 1 in events:
            continue
        j = i
        while j + 1 in events:
            j += 1
        c["runs"] += 1
        if not any(i <= t <= j + 1 for t in confirmed):
            if j == last:
                c["pending_runs"] += 1
                continue
            c["lost_runs"] += 1
            c["lost_single" if i == j else "lost_multi"] += 1
        elif i not in confirmed:
            c["later_runs"] += 1
    return c


def replay(task: tuple[Path, Path, int, bool]) -> Counter[str]:
    source, cache, gate, audit = task
    record = json.loads(cache.read_bytes())
    heads = set(record["heads"]["tripl"])
    if len(heads) != len(record["heads"]["tripl"]) or any(
        not record["start_index"] <= i < record["start_index"] + record["hours"] for i in heads
    ):
        raise ValueError("invalid point hit in checkpoint")
    c = Counter(series=1, hours=record["hours"], active=int(bool(heads)))
    if not heads:
        return c
    data = json.loads(source.read_bytes())
    origin = datetime.fromisoformat(data["start"])
    points = [d.SeriesPoint(origin + i * HOUR, x) for i, x in enumerate(data["count"])]
    events = {}
    for i in sorted(heads):
        timing, delta = scan(points, i, gate, False)
        if timing not in (IMMEDIATE, UNCONFIRMED):
            c["unreconstructed"] += 1
            timing = IMMEDIATE
        if timing == UNCONFIRMED and audit:
            timing, delta = scan(points, i, gate, True)
            c["audited"] += 1
            if timing not in (IMMEDIATE, UNCONFIRMED):
                c["changed_head"] += 1
                timing = IMMEDIATE
        if timing == UNCONFIRMED:
            if i + 1 in heads:
                c["newer"] += 1
            elif i + 3 == len(points):
                c["censored"] += 1
            elif scan(points, i + 1, gate, audit)[0] == NEXT_HOUR:
                timing = NEXT_HOUR
            else:
                c["isolated"] += 1
                c["isolated_drop" if delta < 0 else "isolated_spike"] += 1
                c["isolated_30pct"] += int(abs(delta) >= 0.30)
        events[i] = timing
    c.update(counts(events, len(points) - 3))
    return c


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    root = args.folder.parent.parent
    run(root, args.folder)
    manifest = verify(root)
    report: dict[str, object] = {"run": args.folder.name, "audit": args.audit}
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        for gate, key in ((0, "low"), (50, "all")):
            tasks = [
                (
                    root / "compact" / f"{name}.json",
                    args.folder / f"m{gate}-{j}.json",
                    gate,
                    args.audit,
                )
                for j, name in enumerate(manifest[key])
            ]
            totals: Counter[str] = Counter()
            for n, row in enumerate(pool.map(replay, tasks), 1):
                totals.update(row)
                if n % 50 == 0:
                    print(key, n, totals["heads"], flush=True)
            report[key] = dict(totals)
            write_json(args.output, report)
            print(key, totals, flush=True)


if __name__ == "__main__":
    main()
