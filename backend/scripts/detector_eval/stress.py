"""Run a paired intervention against Tripl on exactly the hours used by injections."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta
from importlib import import_module
from pathlib import Path
from typing import Any

from .archive_replay import _scan
from .hourly import verify, write_json
from .injections import TESTS, perturb, scores
from .rescore import read


def visible(detector: Any, points: list[Any], settings: Any, i: int, n: int) -> list[bool]:
    seen: set[int] = set()
    result = []
    for end in range(i + 3, i + 3 + n):
        primary, trend, _ = _scan(detector, points, settings, end)
        anchors = {k for k in primary | trend if k >= i}
        result.append(bool(anchors - seen))
        seen.update(anchors)
    return result


def one(path: Path, i: int, mec: int, target: Path) -> None:
    detector = import_module("tripl.core.analyzers.anomaly_detector")
    row = read(path)
    xs = tuple(map(float, row["count"]))
    start = datetime.fromisoformat(row["start"])
    settings = detector.AnomalyDetectionSettings(14, 7, 4.0, mec)

    def run(values: tuple[float, ...], n: int) -> dict[str, list[bool]]:
        pts = [
            detector.SeriesPoint(start + timedelta(hours=j), x)
            for j, x in enumerate(values[: i + n + 2])
        ]
        return {**scores(values, start, i, mec), "tripl": visible(detector, pts, settings, i, n)}

    original = run(xs, 6)
    result = {}
    for key, (n, factor) in TESTS.items():
        altered = run(perturb(xs, i, n, factor), n)
        result[key] = {
            model: [j for j in range(n) if flags[j] and not original[model][j]]
            for model, flags in altered.items()
        }
    write_json(target, result)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("jobs must be positive")
    meta = verify(Path.cwd())
    folder = Path("stress-v2")
    folder.mkdir(exist_ok=True)
    jobs = []
    for k, mec in [("all", 50), ("low", 0)]:
        for j, name in enumerate(meta[k]):
            path = Path("compact") / f"{name}.json"
            xs = read(path)["count"]
            i = len(xs) - 168 + j % 144
            if xs[i] >= max(1, mec):
                jobs.append((path, i, mec, folder / f"{k}-{j}.json"))
                if args.smoke:
                    break
    todo = [t for t in jobs if not t[-1].exists()]
    print(f"{len(jobs) - len(todo)}/{len(jobs)} cached", flush=True)
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(one, *task) for task in todo]
        for num, f in enumerate(as_completed(futures), 1):
            f.result()
            print(f"{num + len(jobs) - len(todo)}/{len(jobs)}", flush=True)
    if args.smoke:
        return
    write_json(Path("stress-results.json"), {p.stem: read(p) for *_, p in jobs})


if __name__ == "__main__":
    main()
