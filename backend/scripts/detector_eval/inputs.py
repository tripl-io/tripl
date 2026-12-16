"""Load labelled time series without trusting the old detector's score columns."""

import csv
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from math import isfinite
from pathlib import Path
from typing import Any

from .cases import Case
from .grid import ExcludedSeries, aggregate, partition

_HISTORY = 7
_VERDICTS = ("expected", "tracking_bug", "false_positive", "real_issue")
type Scope = tuple[str, str, str | None]


def _scope(row: dict[str, Any]) -> Scope:
    if not isinstance(row, dict):
        raise ValueError("expected an object for each signal and series")
    kind, ref, scan = row.get("scope_type"), row.get("scope_ref"), row.get("scan_config_id")
    if not isinstance(kind, str) or not kind or not isinstance(ref, str) or not ref:
        raise ValueError("missing scope_type or scope_ref")
    if scan is not None and (not isinstance(scan, str) or not scan):
        raise ValueError("invalid scan_config_id")
    return kind, ref, scan


def _utc(value: object, *, assume_utc: bool = False) -> datetime:
    if not isinstance(value, str):
        raise ValueError("expected a timestamp")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        if not assume_utc:
            raise ValueError("timestamps must include a UTC offset")
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _series(row: dict[str, Any]) -> Case:
    start = _utc(row.get("start"))
    seconds = row.get("interval_seconds")
    fractional = row.get("fractional", False)
    counts = row.get("count")
    if type(seconds) is not int or seconds <= 0 or not isinstance(fractional, bool):
        raise ValueError("expected positive integer interval_seconds and boolean fractional")
    if (
        not isinstance(counts, list)
        or not counts
        or any(type(c) not in (int, float) or not isfinite(c) for c in counts)
    ):
        raise ValueError("count must contain finite numbers")
    return Case(start, seconds, tuple(map(float, counts)), {}, fractional)


def verdicts(export: Path, history: Path) -> list[Case]:
    doc = json.loads(export.read_text())
    items = doc.get("items") if isinstance(doc, dict) else None
    if (
        not isinstance(items, list)
        or not items
        or doc.get("truncated") is not False
        or type(doc.get("total")) is not int
        or doc["total"] != len(items)
    ):
        raise ValueError("provide a complete, nonempty tripl verdicts export --json")
    rows = json.loads(history.read_text())
    if not isinstance(rows, list):
        raise ValueError("expected a JSON array of series")
    cases: dict[Scope, Case] = {}
    for row in rows:
        key = _scope(row)
        if key in cases:
            raise ValueError("duplicate history for the same scope and scan")
        cases[key] = _series(row)

    labels: dict[Scope, dict[int, str]] = {}
    for item in items:
        key = _scope(item)
        case = cases.get(key)
        if case is None:
            raise ValueError("missing history for a labelled scope and scan")
        elapsed = _utc(item.get("bucket")) - case.start
        index, remainder = divmod(elapsed, timedelta(seconds=case.seconds))
        if remainder or not _HISTORY <= index < len(case.values):
            raise ValueError("verdict must match an exact bucket with at least 7 prior samples")
        targets = labels.setdefault(key, {})
        if index in targets or item.get("verdict") not in _VERDICTS:
            raise ValueError("duplicate signal bucket or invalid verdict")
        targets[index] = item["verdict"]
    return [
        replace(cases[key], labels=dict(sorted(targets.items()))) for key, targets in labels.items()
    ]


def _nab_case(path: Path, labels: object) -> Case:
    if not isinstance(labels, list):
        raise ValueError(f"{path.name}: missing NAB labels")
    anomalies = {_utc(t, assume_utc=True) for t in labels}
    times: list[datetime] = []
    values: list[float] = []
    with path.open(newline="") as stream:
        for row in csv.DictReader(stream):
            times.append(_utc(row.get("timestamp"), assume_utc=True))
            value = float(row.get("value") or "nan")
            if not isfinite(value):
                raise ValueError(f"{path.name}: expected finite NAB values")
            values.append(value)
    if len(times) <= _HISTORY:
        raise ValueError(f"{path.name}: need at least 8 samples")
    step = times[1] - times[0]
    if (
        step.microseconds
        or step <= timedelta()
        or any(t != times[0] + i * step for i, t in enumerate(times))
    ):
        raise ExcludedSeries("irregular grid")
    if len(anomalies) != len(labels) or not anomalies.issubset(times):
        raise ValueError(f"{path.name}: duplicate or unmatched anomaly timestamp")
    targets = {i: "anomaly" if times[i] in anomalies else "normal" for i in range(len(times))}
    return Case(times[0], int(step.total_seconds()), tuple(values), targets, fractional=True)


def nab(root: Path, split: str, seconds: int) -> tuple[list[Case], dict[str, str], list[str]]:
    labels = json.loads((root / "labels/combined_labels.json").read_text())
    data = root / "data"
    files = sorted(data.rglob("*.csv"))
    if not isinstance(labels, dict) or not files:
        raise ValueError("expected NAB labels and at least one CSV under data/")
    cases = []
    excluded = {}
    names = []
    for path in files:
        name = path.relative_to(data).as_posix()
        if partition(name) != split:
            continue
        fractional = not name.startswith(("realTweets/", "realKnownCause/nyc_taxi."))
        try:
            raw = _nab_case(path, labels.get(name))
            cases.append(aggregate(raw, seconds, fractional))
            names.append(name)
        except ExcludedSeries as error:
            excluded[name] = str(error)
    if not cases:
        raise ValueError(f"no usable series for {split}: {excluded}")
    return cases, excluded, names
