"""The dry run scores through the live scorers and reports what differs (tripl-1m41)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.analyzers.anomaly_detector import SCOPE_EVENT
from tripl.models.domain_enums import AnomalyDryRunStatus
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.planned_event import PlannedEvent
from tripl.services.planned_event_service import planned_event_for, retag_planned_anomalies
from tripl.tests._anomaly_dry_run_support import (
    EVAL_END,
    EVAL_START,
    LIVE_COUNTS,
    make_factory,
    run_new_job,
    seeded_database,
)
from tripl.tests.test_detect_scoring_parity import _Fixture, _seed
from tripl.worker.tasks.metrics import detect as metrics_detect
from tripl.worker.tasks.metrics.coverage import covered_buckets_from_scan_jobs


@pytest.fixture(scope="module")
def seeded(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[sessionmaker[Session], _Fixture]]:
    yield from seeded_database(tmp_path_factory)


_HOUR = timedelta(hours=1)


def _summary(job) -> dict:  # type: ignore[no-untyped-def]
    assert job.status == AnomalyDryRunStatus.completed.value, job.error_message
    assert job.result_summary is not None
    return job.result_summary


def _counts(summary: dict, key: str) -> dict[str, int]:
    return {scope: row[key] for scope, row in summary["by_scope_type"].items()}


def test_the_saved_side_is_what_live_detection_writes(tmp_path: Path) -> None:
    """With the draft equal to the saved settings, both sides match the live rows."""
    for factory in make_factory(tmp_path / "parity.db"):
        with factory() as session:
            fixture = _seed(session)
            project_id = fixture.config.project_id
        job = run_new_job(factory, project_id)
        summary = _summary(job)

        with factory() as session:
            config = session.get(type(fixture.config), fixture.config.id)
            covered = covered_buckets_from_scan_jobs(
                session,
                scan_config_id=config.id,
                delta=_HOUR,
                history_from=EVAL_START - timedelta(days=30),
                presence_before=EVAL_END,
            )
            metrics_detect._recalculate_metric_anomalies(
                session,
                config,
                evaluation_start=EVAL_START,
                evaluation_end=EVAL_END,
                covered_buckets=covered,
            )
            session.commit()
            live: dict[str, int] = {}
            for row in session.scalars(select(MetricAnomaly)):
                live[str(row.scope_type)] = live.get(str(row.scope_type), 0) + 1

    assert live == LIVE_COUNTS
    assert _counts(summary, "saved") == LIVE_COUNTS
    assert _counts(summary, "draft") == LIVE_COUNTS
    assert summary["appeared"] == 0 and summary["disappeared"] == 0
    assert job.signals == []
    assert summary["scopes_scored"] == summary["scopes_total"] > 0
    assert summary["scopes_unscored"] == 0
    assert summary["partial_reason"] is None


def test_a_raised_sigma_makes_signals_disappear(seeded) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    job = run_new_job(factory, fixture.config.project_id, draft={"sigma_threshold": 30.0})
    summary = _summary(job)

    assert summary["appeared"] == 0
    assert summary["disappeared"] > 0
    assert summary["signals_draft"] == summary["signals_saved"] - summary["disappeared"]
    assert {row["change"] for row in job.signals} == {"disappeared"}
    # The strong project-level spike still clears sigma 30; the weak ones do not.
    assert _counts(summary, "draft")["project_total"] < LIVE_COUNTS["project_total"]


def test_a_lowered_sigma_makes_signals_appear(seeded) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    job = run_new_job(factory, fixture.config.project_id, draft={"sigma_threshold": 1.5})
    summary = _summary(job)

    assert summary["appeared"] > 0
    assert summary["disappeared"] == 0
    assert all(row["change"] == "appeared" for row in job.signals)
    # Appearing signals were never stored, so none carries a verdict.
    assert summary["verdicts"]["appeared"]["none"] == summary["appeared"]


def test_turning_events_off_in_the_draft_removes_every_event_signal(seeded) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    job = run_new_job(factory, fixture.config.project_id, draft={"detect_events": False})
    summary = _summary(job)

    assert _counts(summary, "saved")["event"] == LIVE_COUNTS["event"]
    assert _counts(summary, "draft").get("event", 0) == 0
    assert summary["by_scope_type"]["event"]["disappeared"] == LIVE_COUNTS["event"]
    # Nothing else moved.
    for scope in ("project_total", "event_type", "metric"):
        assert summary["by_scope_type"][scope]["disappeared"] == 0
        assert summary["by_scope_type"][scope]["appeared"] == 0
    assert {row["scope_type"] for row in job.signals} == {SCOPE_EVENT}


def test_ignoring_overrides_changes_only_the_overridden_scope(seeded) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    project_id = fixture.config.project_id
    with_overrides = _summary(run_new_job(factory, project_id))
    without = _summary(run_new_job(factory, project_id, ignore_overrides=True))

    assert without["ignore_overrides"] is True
    # The tuned event carries the same spike and drop as its twin once its
    # override is gone; every other scope type reads the same.
    assert _counts(without, "saved")["event"] > _counts(with_overrides, "saved")["event"]
    for scope in ("project_total", "event_type", "metric"):
        assert _counts(without, "saved")[scope] == _counts(with_overrides, "saved")[scope]


def test_the_fractional_floor_for_ratio_metrics_survives(seeded) -> None:  # type: ignore[no-untyped-def]
    """A draft min_expected_count gates count series, not a ratio's sub-unit level."""
    factory, fixture = seeded
    job = run_new_job(factory, fixture.config.project_id, draft={"min_expected_count": 100000})
    summary = _summary(job)

    assert summary["by_scope_type"]["event"]["draft"] == 0
    assert summary["by_scope_type"]["project_total"]["draft"] == 0
    ratio_signals = [
        row
        for row in job.signals
        if row["scope_type"] == "metric" and row["detector_kind"] == "fractional"
    ]
    assert ratio_signals == []  # the ratio spike did not disappear
    assert summary["by_scope_type"]["metric"]["draft"] >= 1


def test_signals_inside_a_planned_window_are_flagged_and_counted_apart(tmp_path: Path) -> None:
    for factory in make_factory(tmp_path / "planned.db"):
        with factory() as session:
            fixture = _seed(session)
            project_id = fixture.config.project_id
            spike_at = EVAL_START + _HOUR * 10
            session.add(
                PlannedEvent(
                    id=uuid.uuid4(),
                    project_id=project_id,
                    label="Campaign",
                    starts_at=spike_at,
                    ends_at=spike_at + _HOUR,
                    direction="spike",
                )
            )
            session.commit()
        job = run_new_job(factory, project_id, draft={"sigma_threshold": 30.0})

    summary = _summary(job)
    planned_rows = [row for row in job.signals if row["planned"]]
    assert planned_rows
    assert {row["bucket"] for row in planned_rows} == {spike_at.isoformat()}
    assert all(row["direction"] == "spike" for row in planned_rows)
    assert summary["planned"]["disappeared"] == len(planned_rows)
    assert summary["planned"]["saved"] >= len(planned_rows)
    # Planned signals are not part of the headline numbers.
    assert summary["disappeared"] == sum(1 for row in job.signals if not row["planned"])


def test_planned_event_for_agrees_with_retag_planned_anomalies(tmp_path: Path) -> None:
    """The in-memory rule and the stored-row rule tag the same signals the same way."""
    for factory in make_factory(tmp_path / "agree.db"):
        with factory() as session:
            fixture = _seed(session)
            project_id = fixture.config.project_id
            base = EVAL_START
            events = [
                # Overlapping windows: the earlier one keeps the row.
                PlannedEvent(
                    id=uuid.uuid4(),
                    project_id=project_id,
                    label="a",
                    starts_at=base + _HOUR * 3,
                    ends_at=base + _HOUR * 8,
                ),
                PlannedEvent(
                    id=uuid.uuid4(),
                    project_id=project_id,
                    label="b",
                    starts_at=base + _HOUR * 5,
                    ends_at=base + _HOUR * 12,
                ),
                # Direction-bound.
                PlannedEvent(
                    id=uuid.uuid4(),
                    project_id=project_id,
                    label="c",
                    starts_at=base + _HOUR * 14,
                    ends_at=base + _HOUR * 18,
                    direction="drop",
                ),
                # Scope-bound.
                PlannedEvent(
                    id=uuid.uuid4(),
                    project_id=project_id,
                    label="d",
                    starts_at=base + _HOUR * 20,
                    ends_at=base + _HOUR * 24,
                    scope_type="event",
                    scope_ref="somebody-else",
                ),
            ]
            session.add_all(events)
            # One row per bucket and scope: the project total flags spikes, a
            # second (foreign) event scope flags drops.
            series = (
                ("project_total", str(fixture.config.id), "spike"),
                ("event", "somebody-else", "drop"),
            )
            rows = [
                MetricAnomaly(
                    id=uuid.uuid4(),
                    scan_config_id=fixture.config.id,
                    scope_type=scope_type,
                    scope_ref=scope_ref,
                    bucket=base + _HOUR * hour,
                    direction=direction,
                    actual_count=1.0,
                    expected_count=1.0,
                    stddev=1.0,
                    z_score=5.0,
                )
                for hour in range(0, 26)
                for scope_type, scope_ref, direction in series
            ]
            session.add_all(rows)
            session.flush()
            retag_planned_anomalies(session, project_id)
            session.commit()
            stored = list(session.scalars(select(MetricAnomaly)))
            assert any(row.planned_event_id for row in stored)
            assert any(row.planned_event_id is None for row in stored)
            for row in stored:
                expected = planned_event_for(
                    events,
                    scope_type=str(row.scope_type),
                    scope_ref=row.scope_ref,
                    bucket=row.bucket,
                    direction=row.direction,
                )
                assert (expected.id if expected else None) == row.planned_event_id, (
                    row.bucket,
                    row.direction,
                )
