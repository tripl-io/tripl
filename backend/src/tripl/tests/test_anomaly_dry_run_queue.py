"""One dry run at a time per instance; the queue hands over (tripl-1m41)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.anomaly_settings_dry_run_job import AnomalySettingsDryRunJob
from tripl.models.domain_enums import AnomalyDryRunStatus
from tripl.models.project import Project
from tripl.tests._anomaly_dry_run_support import add_job, run_job, seeded_database
from tripl.tests.test_detect_scoring_parity import _Fixture
from tripl.worker.tasks.metrics import dry_run

_PENDING = AnomalyDryRunStatus.pending.value
_RUNNING = AnomalyDryRunStatus.running.value


@pytest.fixture
def seeded(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[sessionmaker[Session], _Fixture]]:
    yield from seeded_database(tmp_path_factory)


def _quiet(session: Session, job: AnomalySettingsDryRunJob) -> None:
    """Switch every scope type off on both sides: the job runs with nothing to score."""
    knobs = {
        **job.saved_settings,
        "detect_project_total": False,
        "detect_event_types": False,
        "detect_events": False,
        "detect_metrics": False,
    }
    job.saved_settings = knobs
    job.draft_settings = knobs
    session.commit()


def _other_project(session: Session) -> uuid.UUID:
    project = Project(
        id=uuid.uuid4(), name="Other", slug=f"other-{uuid.uuid4().hex[:6]}", description=""
    )
    session.add(project)
    session.commit()
    return project.id


@pytest.fixture
def delays(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []
    monkeypatch.setattr(
        dry_run.run_anomaly_settings_dry_run, "delay", lambda job_id: sent.append(job_id)
    )
    return sent


def test_a_job_waits_while_another_project_has_one_running(seeded, delays) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    with factory() as session:
        add_job(
            session,
            fixture.config.project_id,
            status=_RUNNING,
            heartbeat_at=datetime.now(UTC),
        )
        waiting = add_job(session, _other_project(session))
        waiting_id = waiting.id

    job = run_job(factory, waiting_id)

    assert job.status == _PENDING
    assert job.started_at is None
    assert delays == []


def test_the_finishing_job_dispatches_the_next_one(
    seeded, delays, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    monkeypatch.setattr(dry_run, "_get_sync_session", factory)
    with factory() as session:
        first = add_job(session, fixture.config.project_id)
        _quiet(session, first)
        second = add_job(session, _other_project(session))
        first_id, second_id = first.id, second.id
        # Both queued; the first is older.
        first.created_at = datetime.now(UTC) - timedelta(minutes=2)
        session.commit()

    result = dry_run.run_anomaly_settings_dry_run.run(str(first_id))

    assert result["outcome"] == AnomalyDryRunStatus.completed.value
    assert delays == [str(second_id)]
    with factory() as session:
        assert session.get(AnomalySettingsDryRunJob, second_id).status == _PENDING  # type: ignore[union-attr]


def test_a_newer_job_does_not_jump_the_queue(
    seeded, delays, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    monkeypatch.setattr(dry_run, "_get_sync_session", factory)
    with factory() as session:
        older = add_job(session, _other_project(session))
        older.created_at = datetime.now(UTC) - timedelta(minutes=5)
        newer = add_job(session, fixture.config.project_id)
        session.commit()
        older_id, newer_id = older.id, newer.id

    result = dry_run.run_anomaly_settings_dry_run.run(str(newer_id))

    assert result["outcome"] == dry_run.NOT_FIRST
    assert delays == [str(older_id)]
    with factory() as session:
        assert session.get(AnomalySettingsDryRunJob, newer_id).status == _PENDING  # type: ignore[union-attr]


def test_the_beat_requeue_fails_a_stranded_run_and_starts_the_next(
    seeded, delays, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    monkeypatch.setattr(dry_run, "_get_sync_session", factory)
    long_ago = datetime.now(UTC) - timedelta(minutes=20)
    with factory() as session:
        stranded = add_job(
            session, fixture.config.project_id, status=_RUNNING, heartbeat_at=long_ago
        )
        waiting = add_job(session, _other_project(session))
        stranded_id, waiting_id = stranded.id, waiting.id

    result = dry_run.requeue_stranded_anomaly_dry_runs.run()

    assert result == {"failed": 1, "dispatched": 1}
    assert delays == [str(waiting_id)]
    with factory() as session:
        row = session.get(AnomalySettingsDryRunJob, stranded_id)
        assert row is not None
        assert row.status == AnomalyDryRunStatus.failed.value
        assert row.error_message == dry_run.STRANDED_MESSAGE


def test_the_beat_requeue_leaves_a_live_run_alone(
    seeded, delays, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    factory, fixture = seeded
    monkeypatch.setattr(dry_run, "_get_sync_session", factory)
    with factory() as session:
        live = add_job(
            session, fixture.config.project_id, status=_RUNNING, heartbeat_at=datetime.now(UTC)
        )
        add_job(session, _other_project(session))
        live_id = live.id

    result = dry_run.requeue_stranded_anomaly_dry_runs.run()

    assert result == {"failed": 0, "dispatched": 0}
    assert delays == []
    with factory() as session:
        row = session.get(AnomalySettingsDryRunJob, live_id)
        assert row is not None and row.status == _RUNNING
