"""Score hourly replay output. Skipped probes stand for empty scans on both sides."""

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

# The legacy replay scans a 30-hour window and withholds the two newest hours.
_HEAD = 3
_WINDOW = 30
type Rows = set[tuple[int, int]]  # (bucket, scan end)


def _bucket(value: object, end: int) -> int:
    if type(value) is not int or not max(0, end - _WINDOW) <= value <= end - _HEAD:
        raise ValueError("invalid replay bucket")
    return value


def _flips(rows: Rows, last: int) -> set[int]:
    # Any present -> absent transition counts once per bucket. A row falling
    # outside the evaluation window or beyond the last scan is censored.
    return {
        bucket
        for bucket, end in rows
        if end < min(last, bucket + _WINDOW) and (bucket, end + 1) not in rows
    }


def _score(data: dict[str, Any]) -> dict[str, int]:
    first, last = data["first_end"], data["N"]
    if type(first) is not int or type(last) is not int or not _HEAD <= first <= last:
        raise ValueError("invalid replay scan range")
    if data.get("stride", 1) != 1 or not isinstance(data["scans"], list):
        raise ValueError("expected hourly replay scans (stride 1)")
    ends: set[int] = set()
    candidate: Rows = set()
    baseline: Rows = set()
    kept: Rows = set()
    folded: Rows = set()
    for scan in data["scans"]:
        end = scan["end"]
        if type(end) is not int or not first <= end <= last or end in ends:
            raise ValueError("invalid or duplicate replay scan")
        ends.add(end)
        if not all(isinstance(scan[key], list) for key in ("b", "m", "f")):
            raise ValueError("invalid replay rows")
        for row in scan["b"]:
            if not isinstance(row, list) or len(row) < 6 or row[5] not in (0, 1, None):
                raise ValueError("invalid replay candidate row")
            bucket = _bucket(row[0], end)
            if bucket + _HEAD >= first:
                candidate.add((bucket, end))
                if row[5] == 1:
                    kept.add((bucket, end))
        for key, target in (("m", baseline), ("f", folded)):
            for value in scan[key]:
                bucket = _bucket(value, end)
                if bucket + _HEAD >= first:
                    target.add((bucket, end))
    return _counts(first, last, candidate, baseline, kept, folded)


def _counts(
    first: int, last: int, candidate: Rows, baseline: Rows, kept: Rows, folded: Rows
) -> dict[str, int]:
    heads = {i for i, end in candidate if i + _HEAD == end}
    previous = {i for i, end in baseline if i + _HEAD == end}
    flips, old_flips = _flips(candidate, last), _flips(baseline, last)
    later_folds = {
        i
        for i, end in kept
        if any((i, t) in folded for t in range(end + 1, min(last, i + _WINDOW) + 1))
    }
    return {
        "series": 1,
        "buckets": last - first + 1,
        "candidate_head": len(heads),
        "baseline_head": len(previous),
        "new_head": len(heads - previous),
        "lost_head": len(previous - heads),
        "candidate_flips": len(flips),
        "baseline_flips": len(old_flips),
        "new_flips": len(flips - old_flips),
        "lost_flips": len(old_flips - flips),
        "alert_then_fold": len(later_folds),
    }


def summarize(path: Path) -> dict[str, int]:
    """Aggregate one full-resolution directory without disclosing series data."""
    if re.search(r"_s\d+$", path.name):
        raise ValueError("screening replay cannot measure hourly flips; use stride 1")
    totals: Counter[str] = Counter()
    seen: set[str] = set()
    for source in sorted(path.glob("*.json")):
        try:
            data = json.loads(source.read_bytes())
            series = data["id"]
            if not isinstance(series, str) or not series.strip() or series in seen:
                raise ValueError("invalid or duplicate replay series")
            seen.add(series)
            totals.update(_score(data))
        except (TypeError, KeyError) as exc:
            raise ValueError("invalid replay file structure") from exc
    if not seen:
        raise ValueError("no replay series found")
    return dict(totals)
