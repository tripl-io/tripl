"""Progress, cancel, the time budget, failure and takeover of a dry run (tripl-1m41)."""

from __future__ import annotations

import itertools
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.anomaly_settings_dry_run_job import AnomalySettingsDryRunJob
from tripl.models.domain_enums import AnomalyDryRunStatus
from tripl.tests._anomaly_dry_run_support import (
    LIVE_COUNTS,
    add_job,
    run_job,
    run_new_job,
    seeded_database,
)
from tripl.tests.test_detect_scoring_parity import _Fixture
from tripl.worker.exceptions import SoftTimeLimitExceeded
from tripl.worker.tasks.metrics import dry_run


@pytest.fixture(scope="module")
def seeded(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[sessionmaker[Session], _Fixture]]:
    yield from seeded_database(tmp_path_factory)


def test_progress_counts_every_scope_once(seeded) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    job = run_new_job(factory, fixture.config.project_id, draft={"sigma_threshold": 30.0})

    assert job.status == AnomalyDryRunStatus.completed.value
    assert job.scopes_total == job.scopes_done > 0
    assert job.result_summary is not None
    assert job.result_summary["scopes_scored"] == job.scopes_total
    assert job.started_at is not None and job.completed_at is not None
    assert job.heartbeat_at is not None


def test_a_cancel_requested_while_running_keeps_what_was_scored(
    seeded, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    with factory() as session:
        job_id = add_job(session, fixture.config.project_id, draft={"sigma_threshold": 30.0}).id
    real = dry_run._score_scope
    calls = itertools.count(1)

    def score_then_cancel(*args, **kwargs):  # type: ignore[no-untyped-def]
        result = real(*args, **kwargs)
        # Two scopes scored (two sides each); the third check finds the request.
        if next(calls) == 4:
            with factory() as other:
                other.execute(
                    update(AnomalySettingsDryRunJob)
                    .where(AnomalySettingsDryRunJob.id == job_id)
                    .values(cancel_requested=True)
                )
                other.commit()
        return result

    monkeypatch.setattr(dry_run, "_score_scope", score_then_cancel)
    job = run_job(factory, job_id)

    assert job.status == AnomalyDryRunStatus.cancelled.value
    assert job.result_summary is not None
    assert job.result_summary["partial_reason"] == "cancelled"
    assert job.result_summary["scopes_scored"] == 2
    assert job.result_summary["scopes_unscored"] == job.scopes_total - 2


def test_a_job_cancelled_while_pending_is_never_scored(
    seeded, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    with factory() as session:
        job_id = add_job(
            session,
            fixture.config.project_id,
            status=AnomalyDryRunStatus.cancelled.value,
            cancel_requested=True,
        ).id
    monkeypatch.setattr(dry_run, "_score_scope", lambda *a, **k: pytest.fail("scored"))

    job = run_job(factory, job_id)

    assert job.status == AnomalyDryRunStatus.cancelled.value
    assert job.result_summary is None


def test_the_time_budget_ends_a_run_as_partial_and_counts_no_unscored_scope(
    seeded,
) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    ticks = itertools.count(0, 100)  # the clock jumps 100 s per reading

    job = run_new_job(
        factory,
        fixture.config.project_id,
        draft={"sigma_threshold": 30.0},
        budget_seconds=250,
        clock=lambda: float(next(ticks)),
    )

    summary = job.result_summary
    assert job.status == AnomalyDryRunStatus.partial.value
    assert summary is not None
    assert summary["partial_reason"] == "time_budget"
    assert summary["scopes_scored"] == 2 < summary["scopes_total"]
    assert summary["scopes_unscored"] == summary["scopes_total"] - 2
    # Busiest first: the project total and the first catalog metric were scored,
    # so the other scope types are absent, not reported as "no change".
    assert set(summary["by_scope_type"]) == {"project_total", "metric"}
    assert job.scopes_done == 2
    assert sum(row["saved"] for row in summary["by_scope_type"].values()) < sum(
        LIVE_COUNTS.values()
    )


def test_a_soft_time_limit_ends_the_run_as_partial(seeded, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    real = dry_run._score_scope
    calls = itertools.count(1)

    def interrupted(*args, **kwargs):  # type: ignore[no-untyped-def]
        if next(calls) == 5:
            raise SoftTimeLimitExceeded
        return real(*args, **kwargs)

    monkeypatch.setattr(dry_run, "_score_scope", interrupted)
    job = run_new_job(factory, fixture.config.project_id, draft={"sigma_threshold": 30.0})

    assert job.status == AnomalyDryRunStatus.partial.value
    assert job.result_summary is not None
    assert job.result_summary["scopes_scored"] == 2


def test_a_failure_ends_the_run_as_failed(seeded, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded

    def boom(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise ValueError("secret-host.internal refused the connection")

    monkeypatch.setattr(dry_run, "_score_scope", boom)
    job = run_new_job(factory, fixture.config.project_id, draft={"sigma_threshold": 30.0})

    assert job.status == AnomalyDryRunStatus.failed.value
    assert job.result_summary is None and job.signals is None
    assert job.error_message and "secret-host" not in job.error_message
    assert job.completed_at is not None


def test_a_stale_heartbeat_is_reclaimed_on_redelivery(seeded) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    stale = datetime.now(UTC) - timedelta(minutes=10)
    with factory() as session:
        job_id = add_job(
            session,
            fixture.config.project_id,
            draft={"sigma_threshold": 30.0},
            status=AnomalyDryRunStatus.running.value,
            heartbeat_at=stale,
            started_at=stale,
            scopes_done=3,
            scopes_total=9,
        ).id

    job = run_job(factory, job_id)

    assert job.status == AnomalyDryRunStatus.completed.value
    assert job.scopes_done == job.scopes_total
    assert job.heartbeat_at is not None and job.heartbeat_at > stale


def test_a_fresh_heartbeat_is_not_taken_over(seeded, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    now = datetime.now(UTC)
    with factory() as session:
        job_id = add_job(
            session,
            fixture.config.project_id,
            status=AnomalyDryRunStatus.running.value,
            heartbeat_at=now,
            scopes_done=3,
            scopes_total=9,
        ).id
    monkeypatch.setattr(dry_run, "_score_scope", lambda *a, **k: pytest.fail("scored"))

    job = run_job(factory, job_id)

    assert job.status == AnomalyDryRunStatus.running.value
    assert job.scopes_done == 3


def test_the_claim_leaves_an_unknown_job_alone(seeded) -> None:  # type: ignore[no-untyped-def]
    factory, _ = seeded
    with factory() as session:
        assert dry_run.claim_job(session, uuid.uuid4()) == dry_run.BUSY


@pytest.fixture
def fresh(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[sessionmaker[Session], _Fixture]]:
    """A database of its own: the module one holds jobs other tests left waiting."""
    yield from seeded_database(tmp_path_factory)


def test_setup_keeps_the_heartbeat_fresh(fresh, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    """Enumerating scopes can be slow: it must beat between its queries."""
    factory, fixture = fresh
    real = dry_run._enumerate_scopes
    beats: list[int] = []

    def counting(session, job, contexts, sides, beat=lambda: None):  # type: ignore[no-untyped-def]
        def counted() -> None:
            beats.append(1)
            beat()

        return real(session, job, contexts, sides, beat=counted)

    monkeypatch.setattr(dry_run, "_enumerate_scopes", counting)
    run_new_job(factory, fixture.config.project_id, draft={"sigma_threshold": 30.0})

    assert len(beats) >= 3


def test_a_run_the_beat_already_failed_is_not_flipped_back(
    fresh, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = fresh
    real = dry_run._score_scope
    with factory() as session:
        job_id = add_job(session, fixture.config.project_id, draft={"sigma_threshold": 30.0}).id

    def strand_then_score(*args, **kwargs):  # type: ignore[no-untyped-def]
        with factory() as other:
            other.execute(
                update(AnomalySettingsDryRunJob)
                .where(AnomalySettingsDryRunJob.id == job_id)
                .values(status=AnomalyDryRunStatus.failed.value, error_message="stranded")
            )
            other.commit()
        return real(*args, **kwargs)

    monkeypatch.setattr(dry_run, "_score_scope", strand_then_score)
    job = run_job(factory, job_id)

    assert job.status == AnomalyDryRunStatus.failed.value
    assert job.error_message == "stranded"
    assert job.result_summary is None


def test_a_soft_limit_outside_scoring_still_ends_partial(
    fresh, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = fresh
    real = dry_run._cancel_requested
    calls = itertools.count(1)

    def interrupted(*args, **kwargs):  # type: ignore[no-untyped-def]
        if next(calls) == 3:
            raise SoftTimeLimitExceeded
        return real(*args, **kwargs)

    monkeypatch.setattr(dry_run, "_cancel_requested", interrupted)
    job = run_new_job(factory, fixture.config.project_id, draft={"sigma_threshold": 30.0})

    assert job.status == AnomalyDryRunStatus.partial.value
    assert job.result_summary is not None
    assert job.result_summary["scopes_scored"] == 2
