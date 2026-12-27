"""Pure release-regression model for app-version metrics.

1. Maturity gate: active share/bucket/volume floors; prereleases excluded as both
   subject and baseline.
2. Activation-anchored comparison window over the rollout overlap.
3. Composition-share normalization comparing observed vs expected scope counts.
4. Deficit-only ``missing`` vs ``volume_drop`` classification.
5. Handover: a clean, comparable newest release still smaller than its baseline
   and within ``handover_max_hours`` yields to its predecessor's findings.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from tripl.core.analyzers.version_activation import (
    DEFAULT_ACTIVATION_MIN_BUCKETS,
    DEFAULT_ACTIVE_SHARE_MIN,
    DEFAULT_MIN_RELEASE_VOLUME,
    activation_bucket,
    released_versions,
)
from tripl.semver import order_versions

# Model defaults. The activation-gate defaults come from ``version_activation`` so this
# model and the app-version series share one gate.
DEFAULT_WINDOW_DAYS = 14
DEFAULT_MIN_EXPECTED = 30.0
DEFAULT_DROP_RATIO = 0.5
DEFAULT_MISSING_RATIO = 0.05
DEFAULT_SIGMA = 3.0
_SMOOTHING = 0.5

# Max age (hours) for predecessor handover: covers the first day of a staged
# rollout with a day margin, while ensuring slow-adoption projects do not show
# the previous release's findings for the newest release's entire lifetime.
DEFAULT_HANDOVER_MAX_HOURS = 48

# Population comparability gate: over scopes seen >= ``min_scope_volume`` times
# in the new release, sum ``max(0, share_new - growth_slack * share_prev)``.
# Counting new-release events avoids catalog-granularity bias, and subtracting
# ``growth_slack * share_prev`` absorbs uniform upward renormalization from a
# real regression up to a ``1 - 1/slack`` volume loss while flagging onboarding
# skew above ``DEFAULT_MAX_EMERGING_SHARE``.
DEFAULT_GROWTH_SLACK = 5.0
DEFAULT_MAX_EMERGING_SHARE = 0.25

KIND_MISSING = "missing"
KIND_VOLUME_DROP = "volume_drop"

# Why a pass concluded what it concluded. Mirrored as the
# ``ReleaseComparabilityReason`` database enum; keep the two in step.
REASON_COMPARABLE = "comparable"
REASON_NO_BASELINE = "no_baseline"
REASON_BASELINE_NO_VOLUME = "baseline_no_volume"
REASON_POPULATION_MISMATCH = "population_mismatch"


@dataclass(frozen=True)
class RegressionSettings:
    active_share_min: float = DEFAULT_ACTIVE_SHARE_MIN
    activation_min_buckets: int = DEFAULT_ACTIVATION_MIN_BUCKETS
    min_release_volume: int = DEFAULT_MIN_RELEASE_VOLUME
    window_days: int = DEFAULT_WINDOW_DAYS
    min_expected: float = DEFAULT_MIN_EXPECTED
    drop_ratio: float = DEFAULT_DROP_RATIO
    missing_ratio: float = DEFAULT_MISSING_RATIO
    sigma: float = DEFAULT_SIGMA
    growth_slack: float = DEFAULT_GROWTH_SLACK
    max_emerging_share: float = DEFAULT_MAX_EMERGING_SHARE
    handover_max_hours: int = DEFAULT_HANDOVER_MAX_HOURS
    # Per-scan ``app_version_prerelease_pattern``, already compiled. Widens the
    # always-on SemVer prerelease-tag rule for builds this project labels some
    # other way ("15.8.0-beta.1" is caught by default; "15.8.0b1" is not).
    prerelease_pattern: re.Pattern[str] | None = None


@dataclass(frozen=True)
class ReleaseRegressionResult:
    scope_ref: str
    version: str
    previous_version: str
    kind: str
    observed_count: int
    expected_count: float
    ratio: float
    share_prev: float
    share_new: float
    release_share: float
    window_from: datetime
    window_to: datetime


@dataclass(frozen=True)
class ReleaseRegressionReport:
    """Result and comparability verdict of one release-regression pass.

    Empty ``results`` with ``comparable=False`` means "not judged", not "clean", so
    ``comparable`` and ``reason`` have no defaults. A population mismatch keeps ``missing`` rows.
    ``emerging_share`` is the maximum across scope partitions, the value the verdict used.
    When ``handed_over`` is set, ``version`` is the predecessor: read the newest release
    from ``latest_active_version``.
    """

    results: list[ReleaseRegressionResult]
    comparable: bool
    reason: str
    emerging_share: float = 0.0
    version: str | None = None
    previous_version: str | None = None
    latest_active_version: str | None = None
    latest_release_share: float | None = None
    handed_over: bool = False


def _window_sum(by_bucket: Mapping[datetime, int], start: datetime, end: datetime) -> int:
    return sum(count for bucket, count in by_bucket.items() if start <= bucket <= end)


def _activation_window_from(
    activation: datetime, latest_bucket: datetime, *, window_days: int
) -> datetime:
    return max(activation, latest_bucket - timedelta(days=window_days))


def _active_releases(
    release_total_by_bucket: Mapping[str, Mapping[datetime, int]],
    all_traffic_by_bucket: Mapping[datetime, int],
    *,
    latest_bucket: datetime,
    settings: RegressionSettings,
) -> dict[str, datetime]:
    """Return versions clearing both share/bucket and volume gates mapped to activation bucket.

    Enforces ``min_release_volume`` over each release's activation window so
    under-volume builds are excluded as both subject and baseline.
    """
    activations: dict[str, datetime] = {}
    for version, by_bucket in release_total_by_bucket.items():
        activation = activation_bucket(
            by_bucket,
            all_traffic_by_bucket,
            share_min=settings.active_share_min,
            min_buckets=settings.activation_min_buckets,
        )
        if activation is None:
            continue
        window_from = _activation_window_from(
            activation, latest_bucket, window_days=settings.window_days
        )
        windowed_total = _window_sum(by_bucket, window_from, latest_bucket)
        if windowed_total < settings.min_release_volume:
            continue
        activations[version] = activation
    return activations


def emerging_share(
    scope_counts: Mapping[str, Mapping[str, Mapping[datetime, int]]],
    *,
    v_new: str,
    v_prev: str,
    window_from: datetime,
    window_to: datetime,
    total_new: int,
    total_prev: int,
    min_scope_volume: float = DEFAULT_MIN_EXPECTED,
    growth_slack: float = DEFAULT_GROWTH_SLACK,
) -> float:
    """Sum excess new-release share ``max(0, share_new - growth_slack * share_prev)``.

    The floor ``min_scope_volume`` is an event count, not a share of the release: in a
    large catalog every scope can sit below a share floor, and the gate would always score 0.
    Shrinking scopes contribute 0, because a real regression shrinks scopes and must not
    suppress its own alert.
    """
    if total_new <= 0 or total_prev <= 0:
        return 0.0
    emerged = 0.0
    for by_version in scope_counts.values():
        new_count = _window_sum(by_version.get(v_new, {}), window_from, window_to)
        if new_count < min_scope_volume:
            # Too few events to say anything: the share of a scope seen a
            # handful of times is mostly Poisson noise, and summing that noise
            # across a long tail is how a veto gets manufactured.
            continue
        new = new_count / total_new
        prev = _window_sum(by_version.get(v_prev, {}), window_from, window_to) / total_prev
        emerged += max(0.0, new - growth_slack * prev)
    return emerged


@dataclass(frozen=True)
class _Aborted:
    """Aborted comparison reason decided from release volumes alone (shared by all partitions)."""

    reason: str
    version: str | None = None
    previous_version: str | None = None


@dataclass(frozen=True)
class _Comparison:
    """Release pair, comparison window, and totals derived from release volumes alone.

    Identical across all scope partitions of a scan so partitions can differ
    only in ``emerging_share``.
    """

    v_new: str
    v_prev: str
    # ``v_new``'s activation bucket, unclamped: the hand-over's age bound is
    # measured from it, and ``window_from`` stops being it once the release is
    # older than the window.
    activation: datetime
    window_from: datetime
    window_to: datetime
    total_new: int
    total_prev: int
    release_share: float


def _select_comparison(
    release_total_by_bucket: Mapping[str, Mapping[datetime, int]],
    all_traffic_by_bucket: Mapping[datetime, int],
    *,
    latest_bucket: datetime,
    settings: RegressionSettings,
    exclude: frozenset[str] = frozenset(),
) -> _Comparison | _Aborted:
    """Pick the subject/baseline pair and the window, or say why there is none.

    ``exclude`` takes releases out of the running as subject and baseline (the
    ramping newest one, when its predecessor's comparison is asked for); their
    traffic stays in the denominator, as a prerelease's does.
    """
    activations = _active_releases(
        release_total_by_bucket,
        all_traffic_by_bucket,
        latest_bucket=latest_bucket,
        settings=settings,
    )
    # Exclude prereleases as both subject and baseline (matching app-version
    # series selection), while keeping their traffic in ``all_traffic_by_bucket``.
    candidates = (
        released_versions(activations, prerelease_pattern=settings.prerelease_pattern) - exclude
    )
    if len(candidates) < 2:
        return _Aborted(REASON_NO_BASELINE)

    ordered = order_versions(candidates)
    v_new = ordered[-1]
    v_prev = ordered[-2]

    window_from = _activation_window_from(
        activations[v_new], latest_bucket, window_days=settings.window_days
    )
    window_to = latest_bucket

    # ``v_new``/``v_prev`` both cleared the ``min_release_volume`` floor in
    # ``_active_releases`` (over their own activation windows), so the subject's
    # windowed total is already above the floor here. A usable baseline still
    # requires non-zero volume over the shared comparison window to normalize by.
    total_new = _window_sum(release_total_by_bucket.get(v_new, {}), window_from, window_to)
    total_prev = _window_sum(release_total_by_bucket.get(v_prev, {}), window_from, window_to)
    if total_prev <= 0:
        return _Aborted(REASON_BASELINE_NO_VOLUME, version=v_new, previous_version=v_prev)

    all_window = _window_sum(all_traffic_by_bucket, window_from, window_to)
    return _Comparison(
        v_new=v_new,
        v_prev=v_prev,
        activation=activations[v_new],
        window_from=window_from,
        window_to=window_to,
        total_new=total_new,
        total_prev=total_prev,
        release_share=(total_new / all_window) if all_window > 0 else 0.0,
    )


def _scope_results(
    scope_counts: Mapping[str, Mapping[str, Mapping[datetime, int]]],
    comparison: _Comparison,
    *,
    settings: RegressionSettings,
) -> list[ReleaseRegressionResult]:
    """Per-scope deficits for one partition, before the comparability gate."""
    v_new = comparison.v_new
    v_prev = comparison.v_prev
    window_from = comparison.window_from
    window_to = comparison.window_to
    total_new = comparison.total_new
    total_prev = comparison.total_prev

    results: list[ReleaseRegressionResult] = []
    for scope_ref, by_version in scope_counts.items():
        observed = _window_sum(by_version.get(v_new, {}), window_from, window_to)
        prev_count = _window_sum(by_version.get(v_prev, {}), window_from, window_to)

        share_prev = prev_count / total_prev
        # Gate on absolute evidence, not baseline share (which scales with
        # catalog granularity). Require both ``expected >= min_expected`` and
        # ``prev_count >= min_expected`` so a much larger new release cannot
        # inflate a handful of baseline sightings into a false ``missing`` row.
        expected = total_new * share_prev
        if expected < settings.min_expected or prev_count < settings.min_expected:
            continue

        share_new = observed / total_new
        ratio = (observed + _SMOOTHING) / (expected + _SMOOTHING)

        if ratio < settings.missing_ratio:
            kind = KIND_MISSING
        # Callers pass the project's ``sigma_threshold`` when detection settings exist.
        elif ratio <= settings.drop_ratio and observed < expected - settings.sigma * math.sqrt(
            expected
        ):
            kind = KIND_VOLUME_DROP
        else:
            continue

        results.append(
            ReleaseRegressionResult(
                scope_ref=scope_ref,
                version=v_new,
                previous_version=v_prev,
                kind=kind,
                observed_count=observed,
                expected_count=expected,
                ratio=ratio,
                share_prev=share_prev,
                share_new=share_new,
                release_share=comparison.release_share,
                window_from=window_from,
                window_to=window_to,
            )
        )
    return results


def detect_release_regressions_by_scope(
    *,
    release_total_by_bucket: Mapping[str, Mapping[datetime, int]],
    all_traffic_by_bucket: Mapping[datetime, int],
    scope_counts_by_scope_type: Mapping[str, Mapping[str, Mapping[str, Mapping[datetime, int]]]],
    latest_bucket: datetime,
    settings: RegressionSettings | None = None,
) -> dict[str, ReleaseRegressionReport]:
    """Judge the latest release across all scope partitions under one comparability verdict.

    ``release_total_by_bucket`` holds named releases only. ``all_traffic_by_bucket`` must
    also include "Other" and blank versions, or every activation share is inflated.
    A young release can look clean only because few scopes reach ``min_expected`` yet. While a
    comparable release without findings is smaller than its baseline and within
    ``handover_max_hours``, its predecessor's comparison is returned instead if that one is
    comparable and has findings. Those reports carry ``handed_over=True``.
    """
    settings = settings or RegressionSettings()

    selection = _select_comparison(
        release_total_by_bucket,
        all_traffic_by_bucket,
        latest_bucket=latest_bucket,
        settings=settings,
    )
    if isinstance(selection, _Aborted):
        return _aborted_reports(selection, scope_counts_by_scope_type)
    reports = _judge(selection, scope_counts_by_scope_type, settings=settings)
    ramping = selection.total_new < selection.total_prev
    young = latest_bucket - selection.activation <= timedelta(hours=settings.handover_max_hours)
    if (
        not ramping
        or not young
        or any(not report.comparable or report.results for report in reports.values())
    ):
        return reports
    previous = _select_comparison(
        release_total_by_bucket,
        all_traffic_by_bucket,
        latest_bucket=latest_bucket,
        settings=settings,
        exclude=frozenset({selection.v_new}),
    )
    if isinstance(previous, _Aborted):
        return reports
    previous_reports = _judge(previous, scope_counts_by_scope_type, settings=settings)
    # Only a comparison that judged something is worth showing in the newest
    # release's place. A withheld one (``population_mismatch``) keeps its rows,
    # but handing it over would put "cannot be judged yet" under a header naming
    # a release that WAS judged and came out clean.
    if not any(report.results for report in previous_reports.values()) or not all(
        report.comparable for report in previous_reports.values()
    ):
        return reports
    return {
        scope_type: replace(
            report,
            latest_active_version=selection.v_new,
            latest_release_share=selection.release_share,
            handed_over=True,
        )
        for scope_type, report in previous_reports.items()
    }


def _aborted_reports(
    selection: _Aborted,
    scope_counts_by_scope_type: Mapping[str, object],
) -> dict[str, ReleaseRegressionReport]:
    """One report per partition for a pass that compared nothing."""
    # A fresh list per report: ReleaseRegressionReport is frozen but its
    # ``results`` is not, and one shared empty list would alias across scopes.
    return {
        scope_type: ReleaseRegressionReport(
            results=[],
            comparable=False,
            reason=selection.reason,
            version=selection.version,
            previous_version=selection.previous_version,
            latest_active_version=selection.version,
        )
        for scope_type in scope_counts_by_scope_type
    }


def _judge(
    selection: _Comparison,
    scope_counts_by_scope_type: Mapping[str, Mapping[str, Mapping[str, Mapping[datetime, int]]]],
    *,
    settings: RegressionSettings,
) -> dict[str, ReleaseRegressionReport]:
    """The reports of one comparison, every partition under its one verdict."""
    # Take the maximum ``emerging_share`` across partitions: sparse partitions
    # understate emergence (scopes under ``min_scope_volume`` score 0), and an
    # empty partition scores 0 harmlessly. Suppressed passes still keep
    # ``missing`` rows.
    emerged = max(
        (
            emerging_share(
                scope_counts,
                v_new=selection.v_new,
                v_prev=selection.v_prev,
                window_from=selection.window_from,
                window_to=selection.window_to,
                total_new=selection.total_new,
                total_prev=selection.total_prev,
                min_scope_volume=settings.min_expected,
                growth_slack=settings.growth_slack,
            )
            for scope_counts in scope_counts_by_scope_type.values()
        ),
        default=0.0,
    )
    comparable = emerged <= settings.max_emerging_share
    reason = REASON_COMPARABLE if comparable else REASON_POPULATION_MISMATCH

    reports: dict[str, ReleaseRegressionReport] = {}
    for scope_type, scope_counts in scope_counts_by_scope_type.items():
        results = _scope_results(scope_counts, selection, settings=settings)
        if not comparable:
            # A different user mix can lower a scope's share, but does not explain a scope
            # going silent. Keep ``missing`` rows and drop ``volume_drop`` rows, which the
            # mix alone can produce.
            results = [r for r in results if r.kind == KIND_MISSING]
        reports[scope_type] = ReleaseRegressionReport(
            results=results,
            comparable=comparable,
            reason=reason,
            emerging_share=emerged,
            version=selection.v_new,
            previous_version=selection.v_prev,
            latest_active_version=selection.v_new,
            latest_release_share=selection.release_share,
        )
    return reports
