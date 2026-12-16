"""Resumable, process-parallel hourly evaluation using a frozen offline bundle."""

import argparse
import hashlib
import json
import os
import platform
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from time import monotonic
from typing import Any

from .cases import Case
from .inputs import nab
from .public import benchmark
from .worker import scan

type Row = dict[str, Any]
type Task = tuple[str, Case | Path, int]
MODELS = ("tripl", "seasonal_mad", "weekly_mad", "mad_plus_trend", "weekly_plus_trend")


def burden(rows: list[Row]) -> Row:
    totals: Row = {"series": len(rows)}
    for key in ("hours", "flips", "alert_then_fold"):
        totals[key] = sum(row[key] for row in rows)
    for model in MODELS:
        counts: Counter[str] = Counter()
        for row in rows:
            ref = set(row["first_seen"])
            if model == "tripl":
                hits = ref
            else:
                hits = set(
                    row["heads"]["weekly_mad" if model.startswith("weekly") else "seasonal_mad"]
                )
                if model.endswith("_plus_trend"):
                    hits = hits.union(row["trend_seen"])
            counts.update(
                hours=len(hits),
                episodes=sum(i - 1 not in hits for i in hits),
                shared_hours=len(hits & ref),
                only_tripl=len(ref - hits),
                only_model=len(hits - ref),
                active_series=int(bool(hits)),
            )
        totals[model] = {
            **counts,
            "episodes_per_series_week": counts["episodes"] * 168 / totals["hours"],
        }
    return totals


def write_json(path: Path, data: Any) -> None:
    temp = path.with_suffix(f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(data, allow_nan=False))
    temp.replace(path)


def run_task(task: Task, folder: Path, smoke: bool) -> int:
    from .archive_replay import archive_replay

    key, source, mec = task
    detector = import_module("tripl.core.analyzers.anomaly_detector")
    if isinstance(source, Path):
        row = archive_replay(json.loads(source.read_bytes()), mec, detector, 2 if smoke else 504)
    else:
        trends: list[bool] = []
        hits = scan(
            detector,
            source.start.isoformat(),
            3600,
            list(source.values),
            sorted(source.labels),
            source.fractional,
            True,
            trends,
        )
        row = {"hours": len(hits), "hits": hits, "trends": trends}
    write_json(folder / f"{key}.json", row)
    return int(row["hours"])


def execute(tasks: list[Task], folder: Path, jobs: int, smoke: bool) -> list[Row]:
    remaining = [t for t in tasks if not (folder / f"{t[0]}.json").exists()]
    print(f"{folder.name}: {len(tasks) - len(remaining)}/{len(tasks)} cached", flush=True)
    start = monotonic()
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(run_task, t, folder, smoke) for t in remaining]
        done = 0
        try:
            for i, future in enumerate(as_completed(futures), 1):
                done += future.result()
                elapsed = monotonic() - start
                print(
                    f"{folder.name}: {i + len(tasks) - len(remaining)}/{len(tasks)} | "
                    f"{done} new hours | {elapsed:.0f}s | {done / elapsed:.2f} hours/s",
                    flush=True,
                )
        except BaseException:
            pool.terminate_workers()
            raise
    return [json.loads((folder / f"{key}.json").read_bytes()) for key, _, _ in tasks]


def public_report(root: Path, folder: Path, split: str, jobs: int, smoke: bool) -> Row:
    from dataclasses import replace

    cases, excluded, names = nab(root / "nab", split, 3600)
    if smoke:
        cases = [replace(cases[0], labels={7: "normal", 8: "normal"}, close_delay={})]
        names = names[:1]
    tasks: list[Task] = [(f"{split}-{i}", case, 0) for i, case in enumerate(cases)]
    # Schedule long series first, then restore input order for paired matching.
    tasks.sort(key=lambda t: -len(t[1].labels) if isinstance(t[1], Case) else 0)
    rows = execute(tasks, folder, jobs, smoke)
    ordered = [
        row
        for _, row in sorted(
            zip(tasks, rows, strict=True), key=lambda p: int(p[0][0].split("-")[1])
        )
    ]
    hits = [v for row in ordered for v in row["hits"]]
    trends = [v for row in ordered for v in row["trends"]]
    return {"included": names, "excluded": excluded, "models": benchmark(cases, hits, hits, trends)}


def verify(root: Path) -> Row:
    manifest: Row = json.loads((root / "manifest.json").read_bytes())
    for name, digest in manifest["files"].items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"input mismatch: {name}")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("jobs must be positive")
    root = Path.cwd()
    meta = verify(root)
    runtime = [
        platform.python_version(),
        version("numpy"),
        version("statsmodels"),
        version("scipy"),
    ]
    fingerprint = hashlib.sha256(
        (root / "manifest.json").read_bytes() + str(runtime).encode()
    ).hexdigest()
    folder = root / ("smoke" if args.smoke else "results") / fingerprint[:16]
    folder.mkdir(parents=True, exist_ok=True)
    report: Row = {
        "commit": meta["commit"],
        "runtime": runtime,
        "smoke": args.smoke,
        "run": fingerprint,
    }
    for split in ("holdout", "dev"):
        print(f"NAB {split}", flush=True)
        report[split] = public_report(root, folder, split, args.jobs, args.smoke)
        write_json(folder / "summary.json", report)
    for mec in (0, 50):
        ids = meta["low"] if not mec else meta["all"]
        if args.smoke:
            ids = ids[:1]
        print(f"Replay mec={mec}", flush=True)
        tasks: list[Task] = [
            (f"m{mec}-{i}", root / "compact" / f"{name}.json", mec) for i, name in enumerate(ids)
        ]
        rows = execute(tasks, folder, args.jobs, args.smoke)
        report[f"mec{mec}"] = burden(rows)
        write_json(folder / "summary.json", report)
    write_json(folder / "complete.json", report)
    print(f"COMPLETE {folder}", flush=True)


if __name__ == "__main__":
    main()
