"""A held demo is collected by neither dispatcher, and its stuck jobs are still reaped."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.config import settings
from tripl.models.data_source import DataSource
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.tests._demo_pause import _seed_scan_config
from tripl.worker.db import set_worker_session_factory
from tripl.worker.tasks.metrics import schedule as metrics_schedule

_HOLDS = ["runtime_off", "seeding", "failed", "filling", "paused", "legacy"]


def _demo(session: Session, hold: str | None, *, now: datetime) -> tuple[uuid.UUID, uuid.UUID]:
    seeded = _seed_scan_config(
        session,
        now=now,
        is_demo=True,
        seeded_at=now - timedelta(days=30),
        last_accessed=now - timedelta(days=20) if hold == "paused" else now,
    )
    project = session.get_one(Project, seeded.project_id)
    if hold in ("seeding", "failed"):
        project.generation_status = hold
    elif hold == "filling":
        project.demo_history_status = "filling"
    elif hold == "legacy":
        config = session.get_one(ScanConfig, seeded.scan_config_id)
        source = session.get_one(DataSource, config.data_source_id)
        source.project_id, source.db_type = project.id, "synthetic"
    stuck = ScanJob(
        id=uuid.uuid4(),
        scan_config_id=seeded.scan_config_id,
        status=ScanJobStatus.running.value,
        created_at=now - timedelta(days=2),
        started_at=now - timedelta(days=2),
        updated_at=now - timedelta(days=2),
    )
    session.add(stuck)
    session.commit()
    return seeded.project_id, stuck.id


@pytest.mark.parametrize("hold", [None, *_HOLDS])
def test_both_dispatchers_hold_the_same_demos(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    hold: str | None,
) -> None:
    now = datetime.now(UTC)
    monkeypatch.setattr(settings, "demo_runtime_enabled", hold != "runtime_off")
    set_worker_session_factory(sync_session_factory)
    sent: list[object] = []
    monkeypatch.setattr(
        metrics_schedule.collect_metrics, "apply_async", lambda **kwargs: sent.append(kwargs)
    )
    # The stall sweep would re-queue the fill; it is not what this test is about.
    monkeypatch.setattr(metrics_schedule, "_sweep_stalled_history_fills", lambda *a, **k: None)
    with sync_session_factory() as session:
        project_id, stuck_id = _demo(session, hold, now=now)
        held = metrics_schedule._demo_projects_held(session, {project_id}, now=now)
    assert held == ({project_id} if hold else set())

    metrics_schedule.check_metrics_due.run()

    assert len(sent) == (0 if hold else 1)
    with sync_session_factory() as session:
        status = session.scalar(select(ScanJob.status).where(ScanJob.id == stuck_id))
    assert status == ScanJobStatus.failed.value
