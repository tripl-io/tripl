"""Read-time retention and release maturity of per-app-version series.

The event version charts (whole counts) and the catalog-metric version charts
(counts, ratios, averages) decide which versions stay visible, which are active
and which one is latest through :func:`rollup_versions`. Pure functions only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from tripl.core.analyzers.version_activation import active_release_versions, released_versions
from tripl.schemas.event_metric import AppVersionInfo
from tripl.semver import APP_VERSION_OTHER_LABEL, order_versions

# (version, is_other)
VersionKey = tuple[str, bool]
VersionRows = Mapping[VersionKey, Sequence[tuple[datetime, float]]]


@dataclass(frozen=True, slots=True)
class VersionRollup:
    """The displayed versions, newest first with "Other" last, and their rows."""

    latest_version: str | None
    versions: list[AppVersionInfo]
    rows: dict[VersionKey, list[tuple[datetime, float]]]


def _retained_versions(
    ordered_versions: Sequence[str],
    *,
    active: set[str],
    released: set[str],
    keep: int,
) -> set[str]:
    """The ``keep`` versions shown as their own series, of ``ordered_versions``
    (newest first).

    Slots go to released active versions, then released inactive ones, then
    prereleases, so a higher-SemVer dev build that never took real traffic
    cannot push a shipped release into "Other".
    """
    if keep <= 0:
        return set()
    by_priority = sorted(ordered_versions, key=lambda v: (v not in released, v not in active))
    return set(by_priority[:keep])


def rollup_versions(
    rows: VersionRows,
    maturity_rows: VersionRows | None,
    *,
    keep: int,
    pattern: re.Pattern[str] | None,
    share_min: float,
    count_shaped: bool,
) -> VersionRollup:
    """Fold ``rows`` into the versions to display and pick the latest release.

    Retention is decided once over the whole requested window, so a version
    cannot flip in and out of "Other" between collection chunks.

    ``maturity_rows`` are the project-total version rows: a rare event or a
    ratio then agrees with every other view on which release is mature. Without
    them the series' own rows are used, except for a fractional metric, whose
    ratios cannot say how much traffic a release carries: every released version
    is active there.
    """
    explicit = {version for version, is_other in rows if not is_other}
    # Prereleases stay visible but are never active or latest.
    released = released_versions(explicit, prerelease_pattern=pattern)
    if not maturity_rows and not count_shaped:
        active = released
    else:
        active = _active_versions(maturity_rows or rows, pattern, share_min) & explicit

    ordered = order_versions(explicit, reverse=True)
    kept = _retained_versions(ordered, active=active, released=released, keep=keep)

    folded: dict[VersionKey, dict[datetime, list[float]]] = {}
    for (version, is_other), version_rows in rows.items():
        own_series = not is_other and version in kept
        key = (version, False) if own_series else (APP_VERSION_OTHER_LABEL, True)
        by_bucket = folded.setdefault(key, {})
        for bucket, value in version_rows:
            by_bucket.setdefault(bucket, []).append(value)

    display_order: list[VersionKey] = [(version, False) for version in ordered if version in kept]
    if (APP_VERSION_OTHER_LABEL, True) in folded:
        display_order.append((APP_VERSION_OTHER_LABEL, True))

    # Until a release is mature (a young project still ramping), the newest
    # displayed released version stands in as the latest.
    latest = next((version for version in ordered if version in active), None) or next(
        (version for version in ordered if version in kept and version in released), None
    )
    return VersionRollup(
        latest_version=latest,
        versions=[
            AppVersionInfo(
                version=version,
                is_other=is_other,
                is_latest=not is_other and version == latest,
                is_active=not is_other and version in active,
            )
            for version, is_other in display_order
        ],
        rows={
            key: sorted(
                (bucket, _fold_values(values, count_shaped=count_shaped))
                for bucket, values in folded[key].items()
            )
            for key in display_order
        },
    )


def _active_versions(
    maturity_rows: VersionRows, pattern: re.Pattern[str] | None, share_min: float
) -> set[str]:
    """Released versions holding a real share of all traffic, "Other" included."""
    all_by_bucket: dict[datetime, float] = {}
    per_version: dict[str, dict[datetime, float]] = {}
    for (version, is_other), rows in maturity_rows.items():
        for bucket, value in rows:
            all_by_bucket[bucket] = all_by_bucket.get(bucket, 0) + value
            if not is_other:
                by_bucket = per_version.setdefault(version, {})
                by_bucket[bucket] = by_bucket.get(bucket, 0) + value
    released = released_versions(per_version, prerelease_pattern=pattern)
    return active_release_versions(
        {version: per_version[version] for version in released},
        all_by_bucket,
        share_min=share_min,
    )


def _fold_values(values: list[float], *, count_shaped: bool) -> float:
    """Combine the versions folded into one display line for one bucket.

    Counts add. A ratio or average is a LEVEL, and levels do not: the mean stays
    within the folded levels, as the true pooled value (whose numerator and
    denominator are not stored) would.
    """
    return sum(values) if count_shaped else sum(values) / len(values)
