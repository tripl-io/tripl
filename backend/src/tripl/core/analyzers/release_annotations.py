"""Automatic "Release <version>" chart annotation selection using activation gates.

Pure functions: ``worker.tasks.metrics.release_annotations`` loads the series and writes
the rows.

Marks a release at its activation bucket (``min_buckets`` consecutive buckets at
``>= share_min`` on ``>= min_volume`` events), never at first sight, and only
for versions absent at the start of the loaded slice.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime

from tripl.core.analyzers.version_activation import (
    DEFAULT_ACTIVATION_MIN_BUCKETS,
    DEFAULT_ACTIVE_SHARE_MIN,
    DEFAULT_MIN_RELEASE_VOLUME,
    activation_bucket,
    released_versions,
)

# Muted slate, so an automatic marker reads as context next to the red a person
# picks for an incident.
RELEASE_ANNOTATION_COLOR = "#94a3b8"


def release_annotation_label(version: str) -> str:
    """The label a release marker carries, and so its permanent de-dup key."""
    return f"Release {version}"


def releases_to_annotate(
    per_bucket_totals_by_version: Mapping[str, Mapping[datetime, float]],
    all_by_bucket: Mapping[datetime, float],
    *,
    share_min: float = DEFAULT_ACTIVE_SHARE_MIN,
    min_buckets: int = DEFAULT_ACTIVATION_MIN_BUCKETS,
    min_volume: float = DEFAULT_MIN_RELEASE_VOLUME,
    prerelease_pattern: re.Pattern[str] | None = None,
) -> dict[str, datetime]:
    """Return versions that shipped inside the slice, mapped to their activation bucket.

    A version with traffic in the first ``min_buckets`` buckets was live before the slice
    and is skipped. If those buckets carry no traffic at all, nothing is marked: every live
    version would look new. The rest must reach ``min_volume`` events and pass
    ``activation_bucket``. Prereleases are never marked.
    """
    leading = sorted(all_by_bucket)[: max(min_buckets, 1)]
    if not leading or sum(all_by_bucket.get(bucket, 0) for bucket in leading) <= 0:
        return {}

    eligible = released_versions(
        per_bucket_totals_by_version, prerelease_pattern=prerelease_pattern
    )
    releases: dict[str, datetime] = {}
    for version in eligible:
        by_bucket = per_bucket_totals_by_version[version]
        if any(by_bucket.get(bucket, 0) > 0 for bucket in leading):
            continue  # live before the slice began: not shipped inside it
        if sum(by_bucket.values()) < min_volume:
            continue
        bucket = activation_bucket(
            by_bucket, all_by_bucket, share_min=share_min, min_buckets=min_buckets
        )
        if bucket is not None:
            releases[version] = bucket
    return releases
