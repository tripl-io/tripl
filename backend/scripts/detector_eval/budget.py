"""Run from backend with the path to a verified, complete hourly replay folder."""

import argparse
from collections import Counter
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from .alternatives import tally
from .calibrated import MODELS, calibrate, detect, residuals
from .cases import Case
from .episodes import score_episodes
from .hourly import verify, write_json
from .injections import TESTS, perturb
from .inputs import nab
from .public import paired
from .rescore import read

type Config = dict[str, tuple[str, float]]
type Row = dict[str, Any]


def evaluate(root: Path, folder: Path, split: str, config: Config) -> Row:
    cases, _, names = nab(root / "nab", split, 3600)
    original = read(folder / "complete.json")[split]
    if names != original["included"]:
        raise ValueError("series mismatch")
    hits = [v for j in range(len(cases)) for v in read(folder / f"{split}-{j}.json")["hits"]]
    ref, matched = score_episodes(cases, hits)
    if ref != original["models"]["all"]["candidate"]["incidents"]:
        raise ValueError("baseline mismatch")
    points = [list(residuals(c, 0)) for c in cases]
    if split == "dev":
        weeks = ref["series_weeks"]
        caps = [int(weeks), int(4 * weeks), ref["fp"]]
        for model in MODELS:
            for label, t in zip(
                ("one", "four", "tripl"), calibrate(cases, points, model, caps), strict=True
            ):
                if t is not None:
                    config[f"{label}/{model}"] = (model, t)
    result: Row = {"tripl": ref, "included": names}
    for key, (model, t) in config.items():
        flags = [v for ps in points for v in detect(ps, model, t)]
        score, events = score_episodes(cases, flags)
        result[key] = {
            **score,
            "threshold": t,
            "paired": paired(matched, events, ref["support"], list(range(len(names)))),
        }
    return result


def private(
    root: Path, folder: Path, ids: list[str], mec: int, config: Config, stress: Row | None = None
) -> Row:
    counts: dict[str, Counter[str]] = {k: Counter() for k in config}
    counts["tripl"] = Counter()
    for j, name in enumerate(ids):
        row = read(folder / f"m{mec}-{j}.json")
        raw = read(root / "compact" / f"{name}.json")
        xs = tuple(map(float, raw["count"]))
        start = row["start_index"]
        if start + row["hours"] != len(xs) - 2:
            raise ValueError("checkpoint length mismatch")
        idx = range(start, len(xs) - 2)
        case = Case(datetime.fromisoformat(raw["start"]), 3600, xs, dict.fromkeys(idx, "normal"))
        points = list(residuals(case, mec))
        tripl = set(row["first_seen"])
        counts["tripl"]["episodes"] += tally([i in tripl for i in idx])
        for key, (model, t) in config.items():
            counts[key]["episodes"] += tally(detect(points, model, t))
        i = len(xs) - 168 + j % 144
        if xs[i] < max(1, mec):
            continue
        challenge = replace(case, labels=dict.fromkeys(range(i, i + 6), "normal"))
        clean = list(residuals(challenge, mec))
        base = {key: detect(clean, *spec) for key, spec in config.items()}
        for s, (n, factor) in TESTS.items():
            altered = list(residuals(replace(challenge, values=perturb(xs, i, n, factor)), mec))
            tag = "all" if mec else "low"
            reference = bool(stress[f"{tag}-{j}"][s]["tripl"]) if stress is not None else False
            if stress is not None:
                counts["tripl"][s] += int(reference)
            for key, spec in config.items():
                flags = detect(altered, *spec)
                hit = any(flags[k] and not base[key][k] for k in range(n))
                counts[key][s] += int(hit)
                if stress is not None:
                    counts[key][s + "_lost"] += int(reference and not hit)
                    counts[key][s + "_gained"] += int(hit and not reference)
        counts["tripl"]["eligible"] += 1
    return dict(counts)


def run(folder: Path, output: Path, stress_file: Path | None = None) -> None:
    root = folder.parents[1]
    meta = verify(root)
    report = read(folder / "complete.json")
    if report["smoke"] or report["commit"] != meta["commit"]:
        raise ValueError("need matching full replay")
    stress = read(stress_file) if stress_file else None
    config: Config = {}
    result: Row = {"run": report["run"]}
    for split in ("dev", "holdout"):
        result[split] = evaluate(root, folder, split, config)
        write_json(output, result)
    for cohort, mec in (("all", 50), ("low", 0)):
        result[cohort] = private(root, folder, meta[cohort], mec, config, stress)
        if result[cohort]["tripl"]["episodes"] != report[f"mec{mec}"]["tripl"]["episodes"]:
            raise ValueError("private baseline mismatch")
        write_json(output, result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--stress", type=Path)
    args = parser.parse_args()
    run(args.folder.resolve(), args.output, args.stress)
