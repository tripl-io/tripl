"""Offline, paired detector evaluation. Only run commits you trust."""

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from time import monotonic
from typing import Any

from .cases import Case
from .inputs import nab, verdicts
from .public import benchmark
from .replay import summarize
from .report import compare, replay_report
from .runner import commit, predict


def _replays(paths: list[Path], base: str, candidate: str) -> dict[str, Any]:
    results = {}
    for path in paths:
        match = re.fullmatch(
            r"([a-f0-9]{8,40})_vs_([a-f0-9]{8,40})_(mec[0-9.]+(?:_noprobe)?)", path.name
        )
        if not match or not candidate.startswith(match[1]) or not base.startswith(match[2]):
            raise ValueError("use the matching candidate_vs_baseline_mecN hourly replay directory")
        if match[3] in results:
            raise ValueError("duplicate replay configuration")
        results[match[3]] = replay_report(summarize(path))
    return results


def _scores(
    cases: list[Case], base: str, candidate: str, deadline: float, *, public: bool = False
) -> dict[str, Any]:
    labels = [case.labels[i] for case in cases for i in sorted(case.labels)]
    digest = hashlib.sha256()
    for c in cases:
        digest.update(
            json.dumps(
                [
                    c.start.isoformat(),
                    c.seconds,
                    c.values,
                    sorted(c.labels.items()),
                    c.fractional,
                    sorted(c.close_delay.items()),
                ]
            ).encode()
        )
    before = predict(base, cases, deadline, first_seen=public)
    after = before if candidate == base else predict(candidate, cases, deadline, first_seen=public)
    return {
        "series": len(cases),
        "samples": len(labels),
        "dataset_sha256": digest.hexdigest(),
        **compare(labels, before, after),
        **({"models": benchmark(cases, before, after)} if public else {}),
    }


def evaluate(argv: list[str]) -> dict[str, Any]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="trusted local baseline commit")
    parser.add_argument("--candidate", default="HEAD", help="trusted local commit (default HEAD)")
    parser.add_argument("--verdicts", type=Path, help="complete verdicts export --json")
    parser.add_argument("--history", type=Path, help="dense histories for the verdicts")
    parser.add_argument("--split", choices=("dev", "holdout"), default="dev")
    parser.add_argument("--interval", choices=("15m", "1h", "6h"), default="1h")
    parser.add_argument("--nab", type=Path, help="NAB root with labels/ and selected data/")
    parser.add_argument(
        "--replay", type=Path, action="append", default=[], help="hourly output dir"
    )
    parser.add_argument("--budget", type=int, default=600, help="seconds for both commits")
    args = parser.parse_args(argv)
    if bool(args.history) != bool(args.verdicts):
        raise ValueError("supply --history with --verdicts")
    if args.budget < 1 or not (args.verdicts or args.nab or args.replay):
        raise ValueError("provide a positive time budget and at least one source")
    start = monotonic()
    base, candidate = commit(args.base), commit(args.candidate)
    report: dict[str, Any] = {"baseline": base, "candidate": candidate}
    if args.replay:
        report["replay"] = _replays(args.replay, base, candidate)
    if args.verdicts:
        report["verdicts"] = _scores(
            verdicts(args.verdicts, args.history), base, candidate, start + args.budget
        )
    if args.nab:
        seconds = {"15m": 900, "1h": 3600, "6h": 21600}[args.interval]
        cases, excluded, names = nab(args.nab, args.split, seconds)
        report["nab"] = {
            "split": args.split,
            "alert_time": "first_scan_reporting_anchor",
            "matching_minutes_after_label_bucket_close": 60,
            "seconds": seconds,
            "included": names,
            "excluded": excluded,
            **_scores(cases, base, candidate, start + args.budget, public=True),
        }
    elapsed = monotonic() - start
    if elapsed > args.budget:
        raise TimeoutError("evaluation budget exceeded")
    return {**report, "elapsed_seconds": round(elapsed, 3)}


if __name__ == "__main__":
    try:
        print(json.dumps(evaluate(sys.argv[1:]), indent=2, allow_nan=False))
    except TimeoutError, subprocess.TimeoutExpired:
        sys.exit("evaluation budget exceeded; reduce the dataset or increase --budget")
    except (OSError, ValueError, OverflowError, subprocess.CalledProcessError) as error:
        sys.exit(f"evaluation failed: {error}")
