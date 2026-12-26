"""Pure rules of the release scorecard: version matching, release status, verdicts.

No I/O here. ``release_scorecard_service`` loads the stored series and counts and
feeds them to these functions, so every rule can be tested with plain dicts.

Everything is judged against the scan's own newest stored bucket, never the wall
clock: a scan that stopped collecting cannot turn events "missing".
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from tripl.core.analyzers.version_activation import (
    DEFAULT_MIN_RELEASE_VOLUME,
    activation_bucket,
    is_prerelease_version,
    resolve_share_min,
)
from tripl.semver import compare_versions, order_versions, parse_version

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
    if compare_versions(left, right) == 0:
        return True
    return _is_build_of(left, right)


def _is_build_of(value: str, target: str) -> bool:
    """Whether ``value`` is the target release with a trailing build number.

    ``6.21.0.1234`` is a build of ``6.21.0``: the extra segment is a build
    counter, not a newer release. Only a full three-part target is extended this
    way, so ``6.21`` never matches ``6.21.1``.
    """
    parsed_target = parse_version(target)
    parsed_value = parse_version(value)
    base = parsed_target.numeric_release
    extended = parsed_value.numeric_release
    if base is None or extended is None or len(base) < 3 or parsed_target.prerelease:
        return False
    return len(extended) > len(base) and extended[: len(base)] == base


@dataclass(frozen=True)
class ReleaseState:
    status: ReleaseStatus
    matched_versions: list[str]
    first_seen_at: datetime | None
    live_since: datetime | None
    latest_bucket: datetime | None
    # Smallest gap between stored buckets: the scan's grid, or zero with one bucket.
    bucket_interval: timedelta = timedelta(0)


def counts_as_target(
    value: str, target: str, prerelease_pattern: re.Pattern[str] | None = None
) -> bool:
    """A stored version is the target release, and not a dev build of it.

    A build the scan marks as a prerelease (``6.21.0+debug`` under a pattern for ``+debug``)
    shares the release's precedence but is not the shipped release, unless the
    target itself is such a build.
    """
    if not version_matches(value, target):
        return False
    if is_prerelease_version(target, prerelease_pattern=prerelease_pattern):
        return True
    return not is_prerelease_version(value, prerelease_pattern=prerelease_pattern)


def matching_versions(
    series: SeriesRows, target: str, prerelease_pattern: re.Pattern[str] | None = None
) -> list[str]:
    """Distinct non-"Other" versions in ``series`` that are the target release."""
    found = {version for (version, is_other) in series if not is_other}
    return order_versions(v for v in found if counts_as_target(v, target, prerelease_pattern))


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
    matched = matching_versions(series, target, prerelease_pattern)
    matched_set = set(matched)
    for (version, is_other), points in series.items():
        for bucket, count in points:
            total_by_bucket[bucket] = total_by_bucket.get(bucket, 0.0) + count
            if not is_other and version in matched_set:
                target_by_bucket[bucket] = target_by_bucket.get(bucket, 0.0) + count
    latest_bucket = max(total_by_bucket) if total_by_bucket else None
    ordered = sorted(total_by_bucket)
    interval = min(
        (b - a for a, b in zip(ordered, ordered[1:], strict=False)), default=timedelta(0)
    )
    seen_buckets = [bucket for bucket, count in target_by_bucket.items() if count > 0]
    if not seen_buckets:
        return ReleaseState("not_seen", matched, None, None, latest_bucket, interval)
    first_seen = min(seen_buckets)
    if is_prerelease_version(target, prerelease_pattern=prerelease_pattern):
        return ReleaseState("prerelease", matched, first_seen, None, latest_bucket, interval)
    live_since: datetime | None = None
    if sum(target_by_bucket.values()) >= min_volume:
        live_since = activation_bucket(
            target_by_bucket, total_by_bucket, share_min=resolve_share_min(share_min)
        )
    status: ReleaseStatus = "live" if live_since is not None else "rolling_out"
    return ReleaseState(status, matched, first_seen, live_since, latest_bucket, interval)


def live_for_long_enough(state: ReleaseState) -> bool:
    """Live for at least ``MISSING_GRACE`` of covered time.

    ``live_since`` is the start of the first live bucket and ``latest_bucket`` the
    start of the newest, possibly still filling, one. The release counts as live
    for the time up to the end of the newest bucket minus one bucket, so a daily
    scan needs a whole bucket after the activation run before anything is
    missing, rather than turning every silent event missing as the run completes.
    """
    if state.status != "live" or state.live_since is None or state.latest_bucket is None:
        return False
    return state.latest_bucket - state.live_since >= MISSING_GRACE + state.bucket_interval


def later_versions(counts_by_version: Mapping[str, float], target: str) -> list[str]:
    """Versions after ``target`` that carried the event, oldest first."""
    return order_versions(
        v
        for v, count in counts_by_version.items()
        if count > 0 and compare_versions(v, target) > 0 and not version_matches(v, target)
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
    carried_type_ids: Collection[object] | None = None,
    prerelease_pattern: re.Pattern[str] | None = None,
) -> Verdict:
    """Verdict for one event in one scan.

    ``counts_by_version`` is the event's stored count per version string in this
    scan (all of its history, "Other" rows excluded). ``carried_type_ids``, when
    given, are the event types the scan stores at all: an event whose type is not
    among them cannot be seen by this scan, so it is "not in scan" rather than
    missing.
    """
    if scan_event_type_id is not None and scan_event_type_id != event_type_id:
        return Verdict("not_in_scan", 0)
    if carried_type_ids is not None and event_type_id not in carried_type_ids:
        return Verdict("not_in_scan", 0)
    target_count = int(
        sum(
            c
            for v, c in counts_by_version.items()
            if c > 0 and counts_as_target(v, target, prerelease_pattern)
        )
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
