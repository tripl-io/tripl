"""Version retention, maturity and latest: one rule for event and metric charts."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from tripl.core.analyzers.version_activation import DEFAULT_ACTIVE_SHARE_MIN
from tripl.semver import APP_VERSION_OTHER_LABEL
from tripl.services.metrics.metric_series_service import _build_metric_version_series
from tripl.services.metrics.metrics_service import _build_app_version_series
from tripl.services.metrics.version_rollup import VersionKey, VersionRollup, rollup_versions

_DAYS = [datetime(2026, 3, 1) + timedelta(days=day) for day in range(3)]
_MATURE = 1000
_TINY = 1


def _counts(**per_day: int) -> dict[VersionKey, list[tuple[datetime, int]]]:
    """``v1_0_0=5`` is five events a day on 1.0.0; ``other`` is the stored tail."""
    return {
        ("tail" if name == "other" else name[1:].replace("_", "."), name == "other"): [
            (day, count) for day in _DAYS
        ]
        for name, count in per_day.items()
    }


def _rollup(
    rows: dict[VersionKey, list[tuple[datetime, int]]], keep: int, *, count_shaped: bool = True
) -> VersionRollup:
    return rollup_versions(
        rows,
        None,
        keep=keep,
        pattern=None,
        share_min=DEFAULT_ACTIVE_SHARE_MIN,
        count_shaped=count_shaped,
    )


@pytest.mark.parametrize(
    ("rows", "keep", "shown", "latest"),
    [
        pytest.param(
            _counts(v1_0_0=_MATURE, v2_0_0=_TINY),
            1,
            ["1.0.0", APP_VERSION_OTHER_LABEL],
            "1.0.0",
            id="active-before-newer-inactive",
        ),
        pytest.param(
            _counts(v1_0_0=_MATURE, v2_0_0=_TINY, v3_0_0=_TINY),
            2,
            ["3.0.0", "1.0.0", APP_VERSION_OTHER_LABEL],
            "1.0.0",
            id="then-newest-inactive",
        ),
        pytest.param(
            _counts(v1_0_0=_TINY, v2_0_0=_TINY),
            1,
            ["2.0.0", APP_VERSION_OTHER_LABEL],
            "2.0.0",
            id="nothing-active-is-plain-semver",
        ),
        pytest.param(
            {**_counts(v1_0_0=_TINY), ("2.0.0-beta.1", False): [(_DAYS[0], _MATURE)]},
            1,
            ["1.0.0", APP_VERSION_OTHER_LABEL],
            "1.0.0",
            id="released-before-prerelease",
        ),
        pytest.param(
            _counts(v1_0_0=_MATURE), 0, [APP_VERSION_OTHER_LABEL], "1.0.0", id="keep-none"
        ),
        pytest.param(
            _counts(v1_0_0=_MATURE, other=5),
            5,
            ["1.0.0", APP_VERSION_OTHER_LABEL],
            "1.0.0",
            id="stored-tail-is-other",
        ),
        pytest.param({}, 5, [], None, id="empty"),
    ],
)
def test_retention_and_latest(
    rows: dict[VersionKey, list[tuple[datetime, int]]],
    keep: int,
    shown: list[str],
    latest: str | None,
) -> None:
    rollup = _rollup(rows, keep)

    assert [info.version for info in rollup.versions] == shown
    assert list(rollup.rows) == [(info.version, info.is_other) for info in rollup.versions]
    assert rollup.latest_version == latest

    # Both tabs are this rollup: same versions, same flags, same volumes.
    event_latest, event_versions, event_series = _build_app_version_series(
        interval="1d", metric_rows_by_series=rows, keep_releases=keep
    )
    metric_latest, metric_versions, metric_series = _build_metric_version_series(
        interval="1d", value_rows_by_series=dict(rows), keep_releases=keep
    )
    assert event_latest == metric_latest == latest
    assert event_versions == metric_versions == rollup.versions
    assert [
        (s.version, s.is_latest, s.is_active, [(p.bucket, p.count) for p in s.data])
        for s in event_series
    ] == [
        (s.version, s.is_latest, s.is_active, [(p.bucket, p.value) for p in s.data])
        for s in metric_series
    ]


@pytest.mark.parametrize(("count_shaped", "folded"), [(True, 30.0), (False, 10.0)])
def test_other_adds_counts_and_averages_levels(count_shaped: bool, folded: float) -> None:
    rollup = _rollup(_counts(v1_0_0=5, v2_0_0=10, other=15), 0, count_shaped=count_shaped)

    assert rollup.rows == {(APP_VERSION_OTHER_LABEL, True): [(day, folded) for day in _DAYS]}
