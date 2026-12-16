"""Full, stride-one replay of a compact hourly count series in an isolated worker."""

from datetime import datetime, timedelta
from math import isfinite
from typing import Any

from .baselines import baselines
from .cases import Case

_HOUR = timedelta(hours=1)
_WINDOW = 30
_HISTORY = 534
_SETTLING = 2
_MIN_END = 8 * 24


def _scan(
    detector: Any, points: list[Any], settings: Any, end: int
) -> tuple[set[int], set[int], dict[int, bool]]:
    """Record the settle decision before outage collapse, restoring the process-local hook."""
    origin = points[0].bucket
    until = origin + end * _HOUR
    decisions: dict[int, bool] = {}
    original = detector._explained_by_shift

    def record(row: Any, size: Any, config: Any) -> bool:
        folded: bool = original(row, size, config)
        decisions[(row.bucket - origin) // _HOUR] = folded
        return folded

    detector._explained_by_shift = record
    try:
        rows = detector.detect_anomalies(
            points[max(0, end - _HISTORY) : end],
            interval=_HOUR,
            evaluation_start=until - _WINDOW * _HOUR,
            evaluation_end=until,
            settings=settings,
            settling_buckets=_SETTLING,
            fill_gaps=True,
        ).anomalies
    finally:
        detector._explained_by_shift = original
    primary = {(r.bucket - origin) // _HOUR for r in rows if r.kind != "trend"}
    trends = {(r.bucket - origin) // _HOUR for r in rows if r.kind == "trend"}
    return primary, trends, decisions


def _replay(detector: Any, case: Case, mec: int, first: int) -> dict[str, Any]:
    points = [detector.SeriesPoint(case.start + i * _HOUR, v) for i, v in enumerate(case.values)]
    settings = detector.AnomalyDetectionSettings(14, 7, 4.0, mec)
    heads = []
    new = []
    new_trends = []
    seen: set[int] = set()
    seen_trends: set[int] = set()
    previous: set[int] = set()
    flipped: set[int] = set()
    kept: set[int] = set()
    folded: set[int] = set()
    start = first - _SETTLING - 1
    # Seed visibility before the first measured scan. Do not charge a pre-existing
    # trend to the first eligible hour merely because the replay started then.
    if first <= len(points):
        prior, seen_trends, _ = _scan(detector, points, settings, first - 1)
        seen = prior | seen_trends
    for end in range(first, len(points) + 1):
        primary, trends, decisions = _scan(detector, points, settings, end)
        head = end - _SETTLING - 1
        if head in primary:
            heads.append(head)
        if (primary | trends) - seen:
            new.append(head)
        if trends - seen_trends:
            new_trends.append(head)
        seen.update(primary | trends)
        seen_trends.update(trends)
        flipped.update(i for i in previous - primary if max(start, end - _WINDOW) <= i)
        previous = primary
        folded.update(i for i in kept if decisions.get(i))
        kept.update(i for i in primary if i >= start and decisions.get(i) is False)
    return dict(
        tripl=heads,
        first_seen=new,
        trend_seen=new_trends,
        flips=len(flipped),
        alert_then_fold=len(folded),
    )


def archive_replay(
    data: dict[str, Any], mec: int, detector: Any, draws: int = 504
) -> dict[str, Any]:
    """Return absolute eligible indices, omitting input samples and identifiers."""
    if type(draws) is not int or draws < 1 or type(mec) is not int or mec < 0:
        raise ValueError("expected a positive scan count and a nonnegative volume gate")
    counts = data.get("count")
    if not isinstance(counts, list) or any(
        type(v) not in (int, float) or not isfinite(v) or v < 0 for v in counts
    ):
        raise ValueError("expected nonnegative finite counts")
    if not isinstance(data.get("start"), str):
        raise ValueError("missing compact start timestamp")
    origin = datetime.fromisoformat(data["start"])
    if origin.tzinfo is None:
        raise ValueError("expected an offset-aware compact start timestamp")
    first = max(_MIN_END, len(counts) - draws + 1)
    start = first - _SETTLING - 1
    indices = range(start, len(counts) - _SETTLING)
    case = Case(origin, 3600, tuple(map(float, counts)), dict.fromkeys(indices, "normal"))
    refs = baselines([case], min_expected_count=mec)
    stats = _replay(detector, case, mec, first)
    heads = {
        k: [i for i, hit in zip(indices, refs[k], strict=True) if hit]
        for k in ("seasonal_mad", "weekly_mad")
    }
    heads["tripl"] = stats.pop("tripl")
    return dict(hours=len(indices), start_index=start, heads=heads, **stats)
