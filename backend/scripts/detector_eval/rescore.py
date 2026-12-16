"""Rescore full v1 checkpoints without rerunning STL. Run in the v1 bundle root."""

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .alternatives import predict, tally
from .cases import Case
from .episodes import score_episodes
from .hourly import burden, verify, write_json
from .inputs import nab
from .public import benchmark, paired

type Row = dict[str, Any]


def read(path: Path) -> Row:
    doc: Row = json.loads(path.read_bytes())
    return doc


def public(root: Path, folder: Path, split: str, original: Row) -> Row:
    cases, _, names = nab(root / "nab", split, 3600)
    if names != original["included"]:
        raise ValueError("NAB subset mismatch")
    hits = []
    trends = []
    predictions: dict[str, list[bool]] = {}
    for j, c in enumerate(cases):
        row = read(folder / f"{split}-{j}.json")
        if len(row["hits"]) != len(c.labels) or len(row["trends"]) != len(c.labels):
            raise ValueError("incomplete public checkpoint")
        hits.extend(row["hits"])
        trends.extend(row["trends"])
        for k, flags in predict(c, 0).items():
            predictions.setdefault(k, []).extend(flags)
    groups = benchmark(cases, hits, hits, trends)
    if groups != original["models"]:
        raise ValueError("NAB summary mismatch")
    for group, mode in [("all", None), ("counts", False), ("continuous", True)]:
        ids = [j for j, c in enumerate(cases) if mode is None or c.fractional == mode]
        chosen = [cases[j] for j in ids]
        mask = [i in ids for i, c in enumerate(cases) for _ in c.labels]
        ref, matched = score_episodes(chosen, [x for x, m in zip(hits, mask, strict=True) if m])
        for k, flags in predictions.items():
            scores, events = score_episodes(
                chosen, [x for x, m in zip(flags, mask, strict=True) if m]
            )
            if k == "rolling_z" and groups[group][k]["incidents"] != scores:
                raise ValueError("rolling reference changed")
            groups[group][k] = {"incidents": scores}
            groups[group]["paired"][k] = paired(matched, events, ref["support"], ids)
    return {"included": names, "models": groups}


def replay(root: Path, folder: Path, ids: list[str], mec: int, original: Row) -> Row:
    rows = [read(folder / f"m{mec}-{j}.json") for j in range(len(ids))]
    if burden(rows) != original:
        raise ValueError("private summary mismatch")
    stats: Row = {}
    for name, row in zip(ids, rows, strict=True):
        raw = read(root / "compact" / f"{name}.json")
        start = row["start_index"]
        end = len(raw["count"]) - 2
        if start + row["hours"] != end:
            raise ValueError("private checkpoint length mismatch")
        c = Case(
            datetime.fromisoformat(raw["start"]),
            3600,
            tuple(raw["count"]),
            dict.fromkeys(range(start, end), "normal"),
        )
        for k, flags in predict(c, mec).items():
            out = stats.setdefault(k, dict(episodes=0, hours=0, shared_hours=0, active_series=0))
            out["episodes"] += tally(flags)
            out["hours"] += sum(flags)
            out["shared_hours"] += sum(flags[i - start] for i in row["first_seen"])
            out["active_series"] += int(any(flags))
    for out in stats.values():
        out["episodes_per_series_week"] = out["episodes"] * 168 / original["hours"]
    return {**original, **stats}


def run(root: Path, folder: Path) -> Row:
    manifest = verify(root)
    report = read(folder / "complete.json")
    key = hashlib.sha256(
        (root / "manifest.json").read_bytes() + str(report["runtime"]).encode()
    ).hexdigest()
    if report["smoke"] or key != report["run"] or report["commit"] != manifest["commit"]:
        raise ValueError("expected a matching complete run")
    result = {**report}
    for split in ("dev", "holdout"):
        result[split] = public(root, folder, split, report[split])
        print(split, "verified", flush=True)
    for mec, ids in [(0, manifest["low"]), (50, manifest["all"])]:
        key = f"mec{mec}"
        result[key] = replay(root, folder, ids, mec, report[key])
        print(key, "verified", flush=True)
    return result


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    write_json(Path("hourly-v2.json"), run(Path.cwd(), args.folder))
