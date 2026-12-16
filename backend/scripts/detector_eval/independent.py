"""Frozen v4 paired hourly challenge. No threshold selection or NAB or private archive inputs."""

import argparse
import csv
import hashlib
import io
import json
import math
import platform
import random
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from time import monotonic
from typing import Any
from zipfile import ZipFile

from .calibrated import detect, residuals
from .cases import Case
from .hourly import verify, write_json
from .stress import visible

SHA = "b70182d0d0508e9abbb79306ce5c0cec34869000f8220175ac83d11dbe845401"
THRESHOLDS = {"rolling_z": 4.4, "cusum": 12.0, "holt_winters": 2.7, "hybrid": 3.5}
PROFILES = ("flat", "daily", "weekly", "growing", "noisy", "low")
FAULTS = {
    "spike": (3.0,),
    "drop": (0.5,),
    "partial": (0.7,) * 3,
    "double": (2.0,) * 3,
    "outage": (0.0,) * 6,
    "rise": (1.5,) * 6,
    "ramp": tuple(1 + j / 10 for j in range(1, 7)),
    "decline": tuple(1 - j / 10 for j in range(1, 7)),
}
H = 672
W = 6
STEP = timedelta(hours=1)
type Task = tuple[str, datetime, tuple[float, ...], int]
type Row = dict[str, Any]


def bikes(path: Path, w: int = W) -> list[Task]:
    if hashlib.sha256(path.read_bytes()).hexdigest() != SHA:
        raise ValueError("unexpected UCI dataset")
    with ZipFile(path) as archive, archive.open("hour.csv") as f:
        rows = {
            datetime.fromisoformat(r["dteday"]).replace(hour=int(r["hr"]), tzinfo=UTC): float(
                r["cnt"]
            )
            for r in csv.DictReader(io.TextIOWrapper(f))
        }
    # Use the dataset's local clock as a fixed grid. Never fill missing hours.
    tasks = []
    first = min(rows) + H * STEP
    for j in range((max(rows) - first).days // 7):
        start = first + j * 168 * STEP
        offsets = list(range(161))
        random.Random(4200 + j).shuffle(offsets)
        for offset in offsets:
            t = start + offset * STEP
            if rows.get(t, 0) < 50:
                continue
            xs = tuple(rows.get(t + k * STEP, -1.0) for k in range(-H, w + 2))
            if min(xs) >= 0:
                tasks.append((f"bike-{j}", t - H * STEP, xs, 50))
                break
    return tasks


def synthetic(profile: str, j: int, w: int = W) -> Task:
    rng = random.Random(f"independent-v4-{profile}-{j}")
    start = datetime(2024, 1, 1, tzinfo=UTC) + rng.randrange(168) * STEP
    values = []
    for i in range(H + w + 2):
        t = start + i * STEP
        mean = 12.0 if profile == "low" else 400.0
        if profile != "flat":
            mean *= 1 + 0.55 * math.sin(2 * math.pi * (t.hour - 9) / 24)
        if profile == "weekly" and t.weekday() >= 5:
            mean *= 0.45
        if profile == "growing":
            mean *= 1 + i / H
        sd = 0.25 * mean if profile == "noisy" else math.sqrt(mean)
        values.append(float(max(0, round(rng.gauss(mean, sd)))))
    return f"{profile}-{j}", start, tuple(values), 0 if profile == "low" else 50


def change(xs: tuple[float, ...], factors: tuple[float, ...]) -> tuple[float, ...]:
    return (
        xs[:H]
        + tuple(float(round(xs[H + j] * f)) for j, f in enumerate(factors))
        + xs[H + len(factors) :]
    )


def score(task: Task, full: bool) -> Row:
    _, start, xs, mec = task

    def run(values: tuple[float, ...], n: int) -> dict[str, list[bool]]:
        c = Case(start, 3600, values, dict.fromkeys(range(H, H + n), "normal"))
        points = list(residuals(c, mec))
        flags = {m: detect(points, m, t) for m, t in THRESHOLDS.items()}
        if full:
            d = import_module("tripl.core.analyzers.anomaly_detector")
            settings = d.AnomalyDetectionSettings(14, 7, 4.0, mec)
            pts = [d.SeriesPoint(start + j * STEP, v) for j, v in enumerate(values)]
            flags["tripl"] = visible(d, pts, settings, H, n)
        return flags

    base = run(xs, W)
    out: Row = {"original": {m: [j for j, x in enumerate(v) if x] for m, v in base.items()}}
    for key, factors in FAULTS.items():
        altered = change(xs, factors)
        if altered == xs:
            out[key] = None
            continue
        flags = run(altered, len(factors))
        out[key] = {
            m: [j for j, x in enumerate(v) if x and not base[m][j]] for m, v in flags.items()
        }
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--fast", action="store_true")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("jobs must be positive")
    root = Path.cwd()
    meta = verify(root)
    runtime = [platform.python_version(), *(version(m) for m in ("numpy", "statsmodels", "scipy"))]
    key = hashlib.sha256((root / "manifest.json").read_bytes() + str(runtime).encode()).hexdigest()
    jobs = bikes(root / "bikes.zip")
    if not jobs:
        raise ValueError("no complete bike windows")
    jobs.extend(synthetic(p, j) for j in range(24) for p in PROFILES)
    if args.smoke:
        jobs = [jobs[0], jobs[-1]]
    mode = "fast" if args.fast else "full"
    cache = root / "cache" / key / mode
    cache.mkdir(parents=True, exist_ok=True)
    todo = [t for t in jobs if not (cache / f"{t[0]}.json").exists()]
    done = len(jobs) - len(todo)
    print(f"{done}/{len(jobs)} cached", flush=True)
    start = monotonic()
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        futures = {pool.submit(score, t, not args.fast): t[0] for t in todo}
        for j, future in enumerate(as_completed(futures), 1):
            write_json(cache / (futures[future] + ".json"), future.result())
            print(f"{done + j}/{len(jobs)} | {monotonic() - start:.1f}s", flush=True)
    if not args.smoke:
        rows = {t[0]: json.loads((cache / f"{t[0]}.json").read_bytes()) for t in jobs}
        write_json(
            root / f"independent-{mode}.json",
            dict(run=key, runtime=runtime, commit=meta["commit"], thresholds=THRESHOLDS, rows=rows),
        )


if __name__ == "__main__":
    main()
