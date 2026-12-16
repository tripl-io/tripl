"""Paired offline comparison of the production detector, PR 626 and the count model.

Detector sources come from git revisions, never from a checkout. The Tripl
scans are slow (one STL fit per hourly scan) and resumable: each series is
cached as a small JSON file. The count model is cheap and always recomputed.
Thresholds are chosen on synthetic seeds 0-11 under an alert cap, never by recall.
"""

import argparse
import json
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from statistics import median
from time import monotonic
from types import ModuleType
from typing import Any

import numpy as np

from .countmodel import scores, starts
from .hourly import write_json
from .independent import FAULTS, PROFILES, STEP, H, Task, bikes, change, synthetic
from .stress import visible

PATH = "backend/src/tripl/core/analyzers/anomaly_detector.py"
ALL_FAULTS = {**FAULTS, "half6": (0.5,) * 6, "quarter6": (0.25,) * 6}
EXT = 336  # extra synthetic hours after the control window, for false-alert exposure
TAIL = 10  # hours after onset needed for "next 6 h" of a 6 h fault
CTL = 30  # consecutive control scans on Tripl stream series
GRID = [round(x, 2) for x in np.arange(2.5, 12.0001, 0.05)]
DETS_NAMES = ("main", "pr626")
NB = ("nb_cap1", "nb_cap4", "nb_main")
Row = dict[str, Any]


def load(rev: str, name: str) -> ModuleType:
    root = Path(__file__).resolve().parents[3]
    source = subprocess.run(
        ["git", "-C", str(root), "show", f"{rev}:{PATH}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    module = ModuleType(name)
    module.__file__ = f"<{rev}>"
    sys.modules[name] = module
    exec(compile(source, module.__file__, "exec"), module.__dict__)  # noqa: S102
    return module


def share_fit(base: ModuleType, other: ModuleType) -> bool:
    """Reuse the pure STL fit cache when both revisions have identical fit code."""

    def shape(f: Any) -> Any:
        return getattr(f, "__wrapped__", f).__code__

    names = ("_fit_components_cached", "_select_seasonal_periods")
    same = all(shape(getattr(base, n)) == shape(getattr(other, n)) for n in names)
    if same:
        other._fit_components_cached = base._fit_components_cached  # type: ignore[attr-defined]
    return same


DETS: dict[str, ModuleType] = {}


def _init(main_rev: str, pr626_rev: str) -> None:
    """Load both detectors in this process; fail loudly if PR 626 is not what we expect."""
    DETS["main"] = load(main_rev, "tripl_main")
    DETS["pr626"] = load(pr626_rev, "tripl_626")
    if not hasattr(DETS["pr626"], "_small_count_drop"):
        raise ValueError("pr626 revision lacks _small_count_drop")
    share_fit(DETS["main"], DETS["pr626"])


def _work(task: Task, faults: bool, n_ctl: int) -> Row:
    return tripl_series(DETS, task, faults, n_ctl)


def tripl_series(dets: dict[str, ModuleType], task: Task, faults: bool, n_ctl: int) -> Row:
    """Per detector: new-anchor flags per scan on the control, detecting steps per fault."""
    _, start, xs, mec = task
    out: Row = {k: {"ctl": [], "faults": {}} for k in dets}

    def flags(d: ModuleType, values: tuple[float, ...], n: int) -> list[bool]:
        pts = [d.SeriesPoint(start + j * STEP, v) for j, v in enumerate(values[: H + n + 3])]
        return visible(d, pts, d.AnomalyDetectionSettings(14, 7, 4.0, mec), H, n)

    for key, d in dets.items():
        out[key]["ctl"] = flags(d, xs, n_ctl)
    if faults:
        for fault, factors in ALL_FAULTS.items():
            altered = change(xs, factors)
            for key, d in dets.items():
                if altered == xs:
                    out[key]["faults"][fault] = None
                    continue
                alt = flags(d, altered, len(factors) + 4)
                ctl = out[key]["ctl"]
                out[key]["faults"][fault] = [s for s, f in enumerate(alt) if f and not ctl[s]]
    return out


def first_hit(alt: list[float], ctl: list[float], th: float, n: int) -> int | None:
    """First hour after onset with a new episode start that the control lacks."""
    a, c = starts(alt, th), starts(ctl, th)
    return next((j for j in range(n + 6) if a[j] and not c[j]), None)


def pick(rates: dict[float, float], cap: float) -> float | None:
    """Closest rate from below the cap; ties go to the higher threshold."""
    ok = [(r, t) for t, r in rates.items() if r <= cap]
    return max(ok)[1] if ok else None


def summarize(hits: list[tuple[int, int | None]]) -> Row:
    """hits are (fault hours, first decision hour). Decisions are wall hours after onset."""
    n = len(hits)
    found = [h for _, h in hits if h is not None]
    return {
        "n": n,
        "recall_fault": sum(h is not None and h <= k + 1 for k, h in hits) / n if n else None,
        "recall_next6": sum(h is not None and h <= k + 5 for k, h in hits) / n if n else None,
        "recall_fault_immediate": sum(h is not None and h <= k - 1 for k, h in hits) / n
        if n
        else None,
        "median_offset": median(found) if found else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bikes", type=Path, default=Path.home() / "tripl-eval-data/bikes.zip")
    parser.add_argument(
        "--out", type=Path, default=Path.home() / "tripl-eval-data/count_compare.json"
    )
    parser.add_argument("--cache", type=Path, default=Path.home() / "tripl-eval-data/count_cache")
    parser.add_argument("--main-rev", default="origin/main")
    parser.add_argument("--pr626-rev", default="feat/small-count-detector")
    parser.add_argument("--dev-control-seeds", type=int, nargs="*", default=[0, 1])
    parser.add_argument("--fault-seeds", type=int, nargs="*", default=[12])
    parser.add_argument("--holdout-control-seeds", type=int, nargs="*", default=[13])
    parser.add_argument("--tripl-bikes", type=int, default=4)
    parser.add_argument("--full", action="store_true", help="every seed and every bike window")
    parser.add_argument("--jobs", type=int, default=1, help="processes for the Tripl scans")
    parser.add_argument("--limit", type=int, help="use only this many seeds per split")
    parser.add_argument("--faults", nargs="*", choices=list(ALL_FAULTS), help="default: all")
    parser.add_argument("--skip-tripl", action="store_true", help="read cached scans, run none")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("jobs must be positive")
    full_faults = not args.faults
    if args.faults:
        for fault in set(ALL_FAULTS) - set(args.faults):
            del ALL_FAULTS[fault]

    top = args.limit or 12
    sets: dict[str, list[Task]] = {"dev": [], "holdout": [], "bikes": []}
    for s, lo in (("dev", 0), ("holdout", 12)):
        sets[s] = [synthetic(p, j, EXT) for j in range(lo, lo + top) for p in PROFILES]
    sets["bikes"] = bikes(args.bikes, TAIL)[: 2 * args.limit if args.limit else None]
    if not sets["bikes"]:
        raise ValueError("no complete bike windows")

    # Tripl jobs: (task, with faults, control scans). Dev controls first.
    if args.full:
        args.dev_control_seeds, args.fault_seeds = list(range(12)), list(range(12, 24))
        args.holdout_control_seeds, args.tripl_bikes = [], len(sets["bikes"])
    by_seed = {s: {t[0]: t for t in ts} for s, ts in sets.items()}
    jobs: list[tuple[Task, bool, int]] = []
    for seed in args.dev_control_seeds:
        jobs += [(by_seed["dev"][f"{p}-{seed}"], False, CTL) for p in PROFILES]
    for seed in args.holdout_control_seeds:
        jobs += [(by_seed["holdout"][f"{p}-{seed}"], False, CTL) for p in PROFILES]
    for seed in args.fault_seeds:
        jobs += [(by_seed["holdout"][f"{p}-{seed}"], True, CTL) for p in PROFILES]
    step = max(1, len(sets["bikes"]) // max(1, args.tripl_bikes))
    jobs += [(t, True, 10) for t in sets["bikes"][::step][: args.tripl_bikes]]
    args.cache.mkdir(parents=True, exist_ok=True)
    began = monotonic()
    tripl: dict[str, Row] = {}
    todo = []
    for task, faults, n_ctl in jobs:
        tag = "-f" + ("" if full_faults else "-" + "+".join(ALL_FAULTS)) if faults else ""
        path = args.cache / f"{task[0]}{tag}-{n_ctl}.json"
        if path.exists():
            tripl[task[0]] = json.loads(path.read_bytes())
        elif not args.skip_tripl:
            todo.append((path, task, faults, n_ctl))
    if todo:
        revs = (args.main_rev, args.pr626_rev)
        print(f"{len(jobs) - len(todo)}/{len(jobs)} cached", flush=True)
        with ProcessPoolExecutor(args.jobs, initializer=_init, initargs=revs) as pool:
            futures = {pool.submit(_work, *t[1:]): t for t in todo}
            for k, future in enumerate(as_completed(futures), 1):
                path, task, *_ = futures[future]
                tripl[task[0]] = future.result()
                write_json(path, tripl[task[0]])
                print(f"{k}/{len(todo)} {task[0]} {monotonic() - began:.0f}s", flush=True)
    # Count model: scores for the control stream and for every intervention.
    nb_ctl: dict[str, list[float]] = {}
    nb_alt: dict[str, dict[str, list[float]]] = {}
    for s in sets:
        for task in sets[s]:
            name, _, xs, _ = task
            nb_ctl[name] = scores(xs, H - 1, len(xs))
            if s == "dev":
                continue
            nb_alt[name] = {}
            for fault, factors in ALL_FAULTS.items():
                altered = change(xs, factors)
                if altered != xs:
                    nb_alt[name][fault] = scores(altered, H - 1, H + len(factors) + 6)

    def nb_events(names: list[str], th: float, hours: int | None = None) -> tuple[int, float]:
        total = weeks = 0.0
        for n in names:
            series = nb_ctl[n] if hours is None else nb_ctl[n][: hours + 1]
            total += sum(starts(series, th))
            weeks += (len(series) - 1) / 168
        return int(total), weeks

    dev_names = [t[0] for t in sets["dev"]]
    rates = {th: nb_events(dev_names, th)[0] / nb_events(dev_names, th)[1] for th in GRID}

    def tripl_rate(det: str, sname: str) -> Row:
        names = [t[0] for t in sets[sname] if t[0] in tripl and len(tripl[t[0]][det]["ctl"]) == CTL]
        events = sum(sum(tripl[n][det]["ctl"]) for n in names)
        weeks = sum(len(tripl[n][det]["ctl"]) for n in names) / 168
        return {
            "series": len(names),
            "events": events,
            "series_weeks": weeks,
            "per_series_week": events / weeks if weeks else None,
        }

    rate = {d: {s: tripl_rate(d, s) for s in ("dev", "holdout")} for d in DETS_NAMES}
    target = rate["main"]["dev"]["per_series_week"]
    thresholds = {
        "nb_cap1": pick(rates, 1.0),
        "nb_cap4": pick(rates, 4.0),
        "nb_main": pick(rates, target) if target is not None else None,
    }

    report: Row = {
        "thresholds": thresholds,
        "dev_rates_nb": {str(t): rates[t] for t in GRID[::10]},
        "false_alerts": {"main": rate["main"], "pr626": rate["pr626"]},
        "tripl_slice": {"jobs": [(t[0], f, n) for t, f, n in jobs], "cached": sorted(tripl)},
    }
    for key, th in thresholds.items():
        if th is None:
            continue
        report["false_alerts"][key] = {}
        for sname in ("dev", "holdout", "bikes"):
            names = [t[0] for t in sets[sname]]
            e, w = nb_events(names, th)
            hrs = {
                n: len(tripl[n]["main"]["ctl"]) for n in names if n in tripl and sname != "bikes"
            }
            same = [n for n in names if n in hrs and hrs[n] == CTL]
            e2, w2 = nb_events(same, th, CTL) if same else (0, 0.0)
            report["false_alerts"][key][sname] = {
                "events": e,
                "series_weeks": w,
                "per_series_week": e / w,
                "same_slice_as_tripl": {
                    "events": e2,
                    "series_weeks": w2,
                    "per_series_week": e2 / w2 if w2 else None,
                },
            }

    # Per-series decision records: (set, profile, fault) -> detector -> first decision hour.
    records: dict[tuple[str, str, str, str], dict[str, int | None]] = {}
    for sname in ("holdout", "bikes"):
        for name, *_ in sets[sname]:
            profile = name.rsplit("-", 1)[0] if sname != "bikes" else "bikes"
            for fault in nb_alt[name]:
                rec: dict[str, int | None] = {}
                for key, th in thresholds.items():
                    if th is not None:
                        rec[key] = first_hit(
                            nb_alt[name][fault],
                            nb_ctl[name][: len(nb_alt[name][fault])],
                            th,
                            len(ALL_FAULTS[fault]),
                        )
                if name in tripl and tripl[name]["main"]["faults"]:
                    for d in DETS_NAMES:
                        steps = tripl[name][d]["faults"].get(fault)
                        rec[d] = None if not steps else min(steps) + 2
                records[(sname, profile, fault, name)] = rec

    def cell(keys: list[tuple[str, str, str, str]], det: str) -> Row:
        return summarize(
            [(len(ALL_FAULTS[k[2]]), records[k][det]) for k in keys if det in records[k]]
        )

    detectors = ["main", "pr626", *[k for k in NB if thresholds[k] is not None]]
    common = [k for k, r in records.items() if "main" in r]
    for scope, ks in (("all", list(records)), ("tripl_slice", common)):
        table: Row = {}
        for det in detectors:
            groups: dict[tuple[str, str, str], list[tuple[str, str, str, str]]] = defaultdict(list)
            for k in ks:
                groups[(k[0], k[1], k[2])].append(k)
            table[det] = {f"{g[0]}/{g[1]}/{g[2]}": cell(v, det) for g, v in groups.items()}
        report[f"cells_{scope}"] = table
    pooled: Row = {}
    for det in detectors:
        pooled[det] = {}
        for sname in ("holdout", "bikes"):
            for fault in ALL_FAULTS:
                pooled[det][f"{sname}/{fault}"] = cell(
                    [k for k in common if k[0] == sname and k[2] == fault], det
                )
    report["pooled_tripl_slice"] = pooled
    paired: Row = {}
    for a, b in [("pr626", "main"), *[(k, "main") for k in NB if thresholds[k] is not None]]:
        paired[f"{a}_vs_{b}"] = {}
        for label, edge in (("fault", 1), ("next6", 5)):
            counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
            for k in common:
                n = len(ALL_FAULTS[k[2]])
                ha = records[k][a] is not None and records[k][a] <= n + edge  # type: ignore[operator]
                hb = records[k][b] is not None and records[k][b] <= n + edge  # type: ignore[operator]
                for tag in (k[2], "ALL"):
                    counts[tag]["gained"] += int(ha and not hb)
                    counts[tag]["lost"] += int(hb and not ha)
                    counts[tag]["both"] += int(ha and hb)
                    counts[tag]["neither"] += int(not ha and not hb)
            paired[f"{a}_vs_{b}"][label] = counts
    report["paired_vs_main"] = paired
    report["meta"] = {
        "seconds": monotonic() - began,
        "main_rev": args.main_rev,
        "pr626_rev": args.pr626_rev,
    }
    write_json(args.out, report)
    print_table(report, detectors)


def print_table(report: Row, detectors: list[str]) -> None:
    print("thresholds", report["thresholds"])
    print("false alerts per series-week")
    for d in detectors:
        fa = report["false_alerts"][d]
        print(
            " ",
            d,
            {
                s: (
                    round(v["per_series_week"], 3) if v["per_series_week"] is not None else None,
                    v.get("events"),
                )
                for s, v in fa.items()
            },
        )
    pooled = report["pooled_tripl_slice"]
    faults = sorted({k.split("/", 1)[1] for k in pooled["main"]}, key=list(ALL_FAULTS).index)
    for sname in ("holdout", "bikes"):
        print(f"{sname}: recall in-fault/next6/median-offset (n)")
        print("  fault".ljust(10), *[d.ljust(16) for d in detectors])
        for f in faults:
            row = []
            for d in detectors:
                c = pooled[d][f"{sname}/{f}"]
                row.append(
                    f"{c['recall_fault']:.2f}/{c['recall_next6']:.2f}/{c['median_offset']}"
                    f" ({c['n']})"
                    if c["n"]
                    else "-"
                )
            print(" ", f.ljust(8), *[r.ljust(16) for r in row])
    print("paired vs main (gained/lost, fault window | next6)")
    for name, v in report["paired_vs_main"].items():
        a, b = v["fault"]["ALL"], v["next6"]["ALL"]
        print(" ", name, f"+{a['gained']}/-{a['lost']} | +{b['gained']}/-{b['lost']}")


if __name__ == "__main__":
    main()
