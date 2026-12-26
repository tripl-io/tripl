"""The per-release traffic every version pass reads: what counts, and as what."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from tripl.core.analyzers.release_regression import detect_release_regressions_by_scope
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.scan_config import ScanConfig
from tripl.tests._catalog_seed import add_event
from tripl.tests._metrics_world import _create_scan_config
from tripl.worker.tasks.metrics import regression
from tripl.worker.tasks.metrics.release_annotations import (
    is_release,
    load_version_series,
    newest_version_bucket,
)

_T0 = datetime(2026, 9, 1, tzinfo=UTC)
_HOUR = timedelta(hours=1)
# (stored value, is_other) of traffic that names no release.
_NAMELESS = [("", False), ("", True), ("Other", True), ("2.0.0", True)]


def _seed(session: Session) -> ScanConfig:
    """Two events and their type, each sending every kind of version value for 3 hours."""
    config = _create_scan_config(session, with_event_type=True)
    config.app_version_column = "app_version"
    config.interval = "1h"
    owners = [{"event_id": add_event(session, config.project_id).id} for _ in range(2)]
    owners.append({"event_type_id": config.event_type_id})
    session.add_all(
        EventMetricBreakdown(
            scan_config_id=config.id,
            bucket=_T0 + _HOUR * hour,
            breakdown_column=column,
            breakdown_value=value,
            is_other=is_other,
            count=10,
            **owner,
        )
        for owner in owners
        for hour in range(3)
        for column, value, is_other in (
            ("app_version", "1.0.0", False),
            *(("app_version", value, is_other) for value, is_other in _NAMELESS),
            ("platform", "ios", False),
        )
    )
    session.commit()
    return config


@pytest.mark.parametrize(("value", "is_other"), _NAMELESS)
def test_other_and_blank_values_name_no_release(value: str, is_other: bool) -> None:
    assert not is_release(value, is_other)
    assert is_release("1.0.0", False)


@pytest.mark.parametrize("hours", [None, 1, 2])
def test_nameless_traffic_counts_in_the_total_only(
    sync_session: Session, hours: int | None
) -> None:
    config = _seed(sync_session)
    time_to = None if hours is None else _T0 + _HOUR * (1 + hours)
    expected = [_T0 + _HOUR * (1 + offset) for offset in range(hours or 2)]

    by_version, traffic = load_version_series(
        sync_session, config, time_from=_T0 + _HOUR, time_to=time_to
    )

    assert by_version == {"1.0.0": {bucket: 20 for bucket in expected}}
    assert traffic == {bucket: 20 * (1 + len(_NAMELESS)) for bucket in expected}


def test_the_regression_pass_reads_the_same_traffic(
    sync_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _seed(sync_session)
    seen: dict[str, object] = {}

    def record(**kwargs: object) -> object:
        seen.update(kwargs)
        return detect_release_regressions_by_scope(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(regression, "detect_release_regressions_by_scope", record)
    regression._recalculate_release_regressions(sync_session, config)
    by_version, traffic = load_version_series(sync_session, config, time_from=_T0)

    def aware(series: dict[datetime, int]) -> dict[datetime, int]:
        return {bucket.replace(tzinfo=UTC): count for bucket, count in series.items()}

    releases = seen["release_total_by_bucket"]
    totals = seen["all_traffic_by_bucket"]
    assert isinstance(releases, dict)
    assert isinstance(totals, dict)
    assert {version: aware(series) for version, series in releases.items()} == by_version
    assert aware(totals) == traffic
    scopes = seen["scope_counts_by_scope_type"]
    assert isinstance(scopes, dict)
    assert [len(refs) for refs in scopes.values()] == [2, 1]
    assert {version for refs in scopes.values() for ref in refs.values() for version in ref} == {
        "1.0.0"
    }


def test_the_newest_bucket_is_the_version_columns_own(sync_session: Session) -> None:
    config = _seed(sync_session)
    config.app_version_column = "absent"

    assert newest_version_bucket(sync_session, config) is None
