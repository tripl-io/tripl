"""Pure rules of the release scorecard: version matching, status, verdicts."""

import re
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from tripl.services.metrics.release_scorecard_model import (
    MISSING_GRACE,
    ReleaseState,
    event_verdict,
    later_versions,
    matching_versions,
    release_state,
    tally,
    version_matches,
)

T0 = datetime(2026, 9, 1, tzinfo=UTC)


def _hours(start: int, stop: int) -> list[datetime]:
    return [T0 + timedelta(hours=h) for h in range(start, stop)]


def _series(**by_version: tuple[int, int, float]) -> dict[tuple[str, bool], list[Any]]:
    """version -> (first hour, stop hour, count per hour)."""
    return {
        (version.replace("_", "."), False): [(b, count) for b in _hours(start, stop)]
        for version, (start, stop, count) in by_version.items()
    }


@pytest.mark.parametrize(
    ("value", "target", "expected"),
    [
        ("6.21", "6.21.0", True),
        ("6.21.0", "6.21", True),
        ("v6.21.0", "6.21.0", True),
        ("6.21.0+456", "6.21.0", True),
        (" 6.21.0 ", "6.21.0", True),
        ("6.21.1", "6.21", False),
        ("6.21.0-beta.1", "6.21.0", False),
        ("", "6.21.0", False),
        ("6.21.0", "", False),
    ],
)
def test_version_matches(value: str, target: str, expected: bool) -> None:
    assert version_matches(value, target) is expected


def test_matching_versions_ignores_other_rows_and_other_releases() -> None:
    series = {
        ("6.21.0", False): [(T0, 1)],
        ("v6.21", False): [(T0, 1)],
        ("6.20.0", False): [(T0, 1)],
        ("6.21.0", True): [(T0, 1)],
    }

    assert sorted(matching_versions(series, "6.21")) == ["6.21.0", "v6.21"]


def test_status_not_seen() -> None:
    state = release_state(_series(**{"6_20_0": (0, 72, 1000)}), "6.21.0")

    assert state.status == "not_seen"
    assert state.matched_versions == []
    assert state.latest_bucket == T0 + timedelta(hours=71)


def test_status_live_since_the_first_bucket_of_a_two_bucket_run() -> None:
    series = _series(**{"6_20_0": (0, 72, 1000), "6_21_0": (30, 72, 500)})

    state = release_state(series, "6.21")

    assert state.status == "live"
    assert state.live_since == T0 + timedelta(hours=30)
    assert state.first_seen_at == T0 + timedelta(hours=30)
    assert state.matched_versions == ["6.21.0"]


def test_status_rolling_out_below_the_traffic_share() -> None:
    series = _series(**{"6_20_0": (0, 72, 1000), "6_21_0": (60, 72, 20)})

    state = release_state(series, "6.21.0")

    assert state.status == "rolling_out"
    assert state.live_since is None
    assert state.first_seen_at == T0 + timedelta(hours=60)


def test_other_rows_count_in_the_traffic_denominator() -> None:
    series = _series(**{"6_21_0": (0, 72, 100)})
    series[("Other", True)] = [(b, 10_000) for b in _hours(0, 72)]

    assert release_state(series, "6.21.0").status == "rolling_out"


def test_prerelease_target_is_never_live() -> None:
    series = _series(**{"6_20_0": (0, 72, 1000), "6_21_0-beta_1": (0, 72, 900)})

    state = release_state(series, "6.21.0-beta.1")

    assert state.status == "prerelease"
    assert state.live_since is None


def _live_state(*, latest_hours: float) -> ReleaseState:
    live_since = T0
    return ReleaseState(
        "live", ["6.21.0"], live_since, live_since, T0 + timedelta(hours=latest_hours)
    )


def test_missing_needs_a_full_day_of_live_data() -> None:
    kwargs: dict[str, Any] = {
        "target": "6.21.0",
        "counts_by_version": {},
        "event_type_id": 1,
        "scan_event_type_id": None,
    }

    just_under = event_verdict(state=_live_state(latest_hours=23.99), **kwargs)
    exactly = event_verdict(
        state=_live_state(latest_hours=MISSING_GRACE.total_seconds() / 3600), **kwargs
    )

    assert just_under.verdict == "too_early"
    assert exactly.verdict == "missing"


def test_missing_is_judged_by_the_scans_newest_bucket_not_the_wall_clock() -> None:
    # A scan that stalled a few hours after go-live: the wall clock has moved on,
    # the data has not, so nothing is "missing".
    state = _live_state(latest_hours=3)

    verdict = event_verdict(
        state=state, target="6.21.0", counts_by_version={}, event_type_id=1, scan_event_type_id=None
    )

    assert verdict.verdict == "too_early"


@pytest.mark.parametrize("status", ["not_seen", "rolling_out", "prerelease"])
def test_a_release_that_is_not_live_never_has_missing_events(status: str) -> None:
    state = ReleaseState(status, [], None, None, T0 + timedelta(days=30))  # type: ignore[arg-type]

    verdict = event_verdict(
        state=state, target="6.21.0", counts_by_version={}, event_type_id=1, scan_event_type_id=None
    )

    assert verdict.verdict == "too_early"


def test_arrived_counts_every_spelling_of_the_target() -> None:
    verdict = event_verdict(
        state=_live_state(latest_hours=100),
        target="6.21",
        counts_by_version={"6.21.0": 5, "v6.21.0": 7, "6.20.0": 99},
        event_type_id=1,
        scan_event_type_id=None,
    )

    assert (verdict.verdict, verdict.target_count) == ("arrived", 12)


def test_arrived_late_names_the_earliest_later_version() -> None:
    verdict = event_verdict(
        state=_live_state(latest_hours=100),
        target="6.21.0",
        counts_by_version={"6.23.0": 1, "6.22.0": 3, "6.20.0": 50},
        event_type_id=1,
        scan_event_type_id=None,
    )

    assert (verdict.verdict, verdict.first_version) == ("arrived_late", "6.22.0")


def test_older_versions_do_not_make_an_event_arrived() -> None:
    assert later_versions({"6.20.0": 10, "6.22.0": 0}, "6.21.0") == []


def test_event_of_another_type_is_not_in_a_type_scoped_scan() -> None:
    verdict = event_verdict(
        state=_live_state(latest_hours=100),
        target="6.21.0",
        counts_by_version={},
        event_type_id=uuid.uuid4(),
        scan_event_type_id=uuid.uuid4(),
    )

    assert verdict.verdict == "not_in_scan"


def test_tally_has_every_key() -> None:
    totals = tally(["arrived", "arrived", "missing"])

    assert totals["arrived"] == 2
    assert totals["missing"] == 1
    assert totals["unknown"] == 0


_COMMON: dict[str, Any] = {
    "target": "6.21.0",
    "counts_by_version": {},
    "event_type_id": 1,
    "scan_event_type_id": None,
}


def test_daily_scan_waits_a_full_bucket_after_the_activation_run() -> None:
    day = timedelta(days=1)
    series = {
        ("6.20.0", False): [(T0 + day * d, 1000.0) for d in range(5)],
        ("6.21.0", False): [(T0 + day * d, 500.0) for d in (1, 2)],
    }

    state = release_state(series, "6.21.0")

    assert state.status == "live"
    assert state.live_since == T0 + day
    assert state.bucket_interval == day
    # D+1 is the second bucket of the run: no grace yet. Missing starts a bucket later.
    assert event_verdict(state=replace(state, latest_bucket=T0 + day * 2), **_COMMON).verdict == (
        "too_early"
    )
    assert event_verdict(state=replace(state, latest_bucket=T0 + day * 3), **_COMMON).verdict == (
        "missing"
    )


def test_hourly_scan_counts_the_grace_from_the_end_of_the_bucket() -> None:
    hour = timedelta(hours=1)
    state = ReleaseState("live", ["6.21.0"], T0, T0, T0 + timedelta(hours=24), hour)

    assert event_verdict(state=state, **_COMMON).verdict == "too_early"
    assert (
        event_verdict(
            state=replace(state, latest_bucket=T0 + timedelta(hours=25)), **_COMMON
        ).verdict
        == "missing"
    )


def test_later_versions_compare_numerically_not_as_text() -> None:
    verdict = event_verdict(
        state=_live_state(latest_hours=100),
        target="6.9.0",
        counts_by_version={"6.10.0": 4, "6.8.0": 90},
        event_type_id=1,
        scan_event_type_id=None,
    )

    assert (verdict.verdict, verdict.first_version) == ("arrived_late", "6.10.0")


def test_a_four_part_build_is_the_same_release_as_a_three_part_target() -> None:
    assert version_matches("6.21.0.1234", "6.21.0")
    assert not version_matches("6.21.1.1234", "6.21.0")
    assert not version_matches("6.21.0.1234", "6.21")
    verdict = event_verdict(
        state=_live_state(latest_hours=100),
        counts_by_version={"6.21.0.1234": 5},
        **{k: v for k, v in _COMMON.items() if k != "counts_by_version"},
    )
    assert (verdict.verdict, verdict.target_count) == ("arrived", 5)


def test_a_dev_build_of_the_release_does_not_count_as_the_release() -> None:
    pattern = re.compile(r"\+debug")
    series = {("6.20.0", False): [(T0, 1000.0)], ("6.21.0+debug", False): [(T0, 900.0)]}

    assert matching_versions(series, "6.21.0", pattern) == []
    assert release_state(series, "6.21.0", prerelease_pattern=pattern).status == "not_seen"
    only_debug = event_verdict(
        state=_live_state(latest_hours=100),
        counts_by_version={"6.21.0+debug": 5},
        prerelease_pattern=pattern,
        **{k: v for k, v in _COMMON.items() if k != "counts_by_version"},
    )
    assert only_debug.verdict == "missing"


def test_a_type_the_scan_never_stores_is_not_in_that_scan() -> None:
    mine, other = uuid.uuid4(), uuid.uuid4()
    kwargs: dict[str, Any] = {
        "state": _live_state(latest_hours=100),
        "target": "6.21.0",
        "counts_by_version": {},
    }

    absent = event_verdict(
        event_type_id=mine, scan_event_type_id=None, carried_type_ids={other}, **kwargs
    )
    present = event_verdict(
        event_type_id=mine, scan_event_type_id=None, carried_type_ids={mine}, **kwargs
    )

    assert absent.verdict == "not_in_scan"
    assert present.verdict == "missing"
