"""Pure rules of the release scorecard: version matching, release status, verdicts.

No I/O here. ``release_scorecard_service`` loads the stored series and counts and
feeds them to these functions, so every rule can be tested with plain dicts.

Everything is judged against the scan's own newest stored bucket, never the wall
clock: a scan that stopped collecting cannot turn events "missing".
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from tripl.semver import compare_versions, order_versions
from tripl.services.version_activation import (
    DEFAULT_MIN_RELEASE_VOLUME,
    activation_bucket,
    is_prerelease_version,
    resolve_share_min,
)

ReleaseStatus = Literal["not_seen", "rolling_out", "live", "prerelease"]
EventVerdict = Literal["arrived", "arrived_late", "too_early", "missing", "not_in_scan", "unknown"]

# How long a release must have been live before a silent event counts as missing.
MISSING_GRACE = timedelta(hours=24)

# version -> {bucket -> count}; "Other" rows are not versions, so they are kept apart.
SeriesRows = Mapping[tuple[str, bool], Sequence[tuple[datetime, float]]]


def version_matches(value: str, target: str) -> bool:
    """Whether a version string from the data is the same release as ``target``.

    SemVer precedence decides, so ``6.21`` matches ``6.21.0``, ``v6.21.0`` and
    ``6.21.0+456``, while ``6.21.0-beta.1`` is a different (earlier) version.
    """
    left = value.strip()
    right = target.strip()
    if not left or not right:
        return False
    return compare_versions(left, right) == 0


@dataclass(frozen=True)
class ReleaseState:
    status: ReleaseStatus
    matched_versions: list[str]
    first_seen_at: datetime | None
    live_since: datetime | None
    latest_bucket: datetime | None


def matching_versions(series: SeriesRows, target: str) -> list[str]:
    """Distinct non-"Other" versions in ``series`` that are the target release."""
    found = {version for (version, is_other) in series if not is_other}
    return order_versions(v for v in found if version_matches(v, target))


def release_state(
    series: SeriesRows,
    target: str,
    *,
    share_min: float | None = None,
    prerelease_pattern: re.Pattern[str] | None = None,
    min_volume: float = DEFAULT_MIN_RELEASE_VOLUME,
) -> ReleaseState:
    """Status of ``target`` in one scan: not seen, rolling out, live or a prerelease.

    "Live" is the activation gate the "Release X" chart markers use
    (``activation_bucket`` plus the volume floor), and the traffic denominator
    includes the "Other" rows, so a rollout is not judged against a trimmed total.
    """
    total_by_bucket: dict[datetime, float] = {}
    target_by_bucket: dict[datetime, float] = {}
    matched = matching_versions(series, target)
    matched_set = set(matched)
    for (version, is_other), points in series.items():
        for bucket, count in points:
            total_by_bucket[bucket] = total_by_bucket.get(bucket, 0.0) + count
            if not is_other and version in matched_set:
                target_by_bucket[bucket] = target_by_bucket.get(bucket, 0.0) + count
    latest_bucket = max(total_by_bucket) if total_by_bucket else None
    seen_buckets = [bucket for bucket, count in target_by_bucket.items() if count > 0]
    if not seen_buckets:
        return ReleaseState("not_seen", matched, None, None, latest_bucket)
    first_seen = min(seen_buckets)
    if is_prerelease_version(target, prerelease_pattern=prerelease_pattern):
        return ReleaseState("prerelease", matched, first_seen, None, latest_bucket)
    live_since: datetime | None = None
    if sum(target_by_bucket.values()) >= min_volume:
        live_since = activation_bucket(
            target_by_bucket, total_by_bucket, share_min=resolve_share_min(share_min)
        )
    status: ReleaseStatus = "live" if live_since is not None else "rolling_out"
    return ReleaseState(status, matched, first_seen, live_since, latest_bucket)


def live_for_long_enough(state: ReleaseState) -> bool:
    """Live for at least ``MISSING_GRACE`` by the scan's newest stored bucket."""
    if state.status != "live" or state.live_since is None or state.latest_bucket is None:
        return False
    return state.latest_bucket - state.live_since >= MISSING_GRACE


def later_versions(counts_by_version: Mapping[str, float], target: str) -> list[str]:
    """Versions after ``target`` that carried the event, oldest first."""
    return order_versions(
        v for v, count in counts_by_version.items() if count > 0 and compare_versions(v, target) > 0
    )


@dataclass(frozen=True)
class Verdict:
    verdict: EventVerdict
    target_count: int
    first_version: str | None = None


def event_verdict(
    *,
    state: ReleaseState,
    target: str,
    counts_by_version: Mapping[str, float],
    event_type_id: object,
    scan_event_type_id: object | None,
) -> Verdict:
    """Verdict for one event in one scan.

    ``counts_by_version`` is the event's stored count per version string in this
    scan (all of its history, "Other" rows excluded).
    """
    if scan_event_type_id is not None and scan_event_type_id != event_type_id:
        return Verdict("not_in_scan", 0)
    target_count = int(
        sum(c for v, c in counts_by_version.items() if version_matches(v, target) and c > 0)
    )
    if target_count > 0:
        return Verdict("arrived", target_count)
    later = later_versions(counts_by_version, target)
    if later:
        return Verdict("arrived_late", 0, later[0])
    if live_for_long_enough(state):
        return Verdict("missing", 0)
    return Verdict("too_early", 0)


def tally(verdicts: Iterable[EventVerdict]) -> dict[str, int]:
    """Count of each verdict, every key present."""
    totals = dict.fromkeys(
        ("arrived", "arrived_late", "too_early", "missing", "not_in_scan", "unknown"), 0
    )
    for verdict in verdicts:
        totals[verdict] += 1
    return totals
