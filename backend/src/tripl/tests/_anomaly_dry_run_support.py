"""Shared fixtures for the detector settings dry run tests (tripl-1m41).

The data is the project of ``test_detect_scoring_parity``: one hourly scan with a
project total, two event types, four events (one tuned by an override, one
silent, one too young) and two catalog metrics (a ratio and a count). Its window
is that test's evaluation window, so the live path's pinned rows apply.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.anomaly_settings_dry_run_job import AnomalySettingsDryRunJob
from tripl.models.domain_enums import AnomalyDryRunStatus
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.services.signals.project_anomaly_settings_service import DRY_RUN_KNOBS
from tripl.tests._scoring_series import _EVAL_END, _EVAL_START, _Fixture, _seed
from tripl.tests._sqlite import enable_sqlite_foreign_keys
from tripl.worker.tasks.metrics import dry_run

EVAL_START: datetime = _EVAL_START
EVAL_END: datetime = _EVAL_END

# What the live path writes for the fixture window, by scope type
# (``test_detect_scoring_parity._PINNED_ROWS``).
LIVE_COUNTS = {"project_total": 8, "event_type": 2, "event": 2, "metric": 2}


def make_factory(path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{path}")
    enable_sqlite_foreign_keys(engine)
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


def seeded_database(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[sessionmaker[Session], _Fixture]]:
    """One seeded database, for a module-scoped ``seeded`` fixture of the read-only tests."""
    for factory in make_factory(tmp_path_factory.mktemp("dry_run") / "dry_run.db"):
        with factory() as session:
            fixture = _seed(session)
        yield factory, fixture


def saved_knobs(session: Session, project_id: uuid.UUID) -> dict[str, Any]:
    """The fixture project's knobs (any other project reads the same ones)."""
    row = session.scalars(select(ProjectAnomalySettings)).first()
    assert row is not None
    return {name: getattr(row, name) for name in DRY_RUN_KNOBS}


def add_job(
    session: Session,
    project_id: uuid.UUID,
    *,
    draft: dict[str, Any] | None = None,
    ignore_overrides: bool = False,
    status: str = AnomalyDryRunStatus.pending.value,
    **columns: Any,
) -> AnomalySettingsDryRunJob:
    """A job over the fixture window; ``draft`` is laid over the saved knobs."""
    saved = saved_knobs(session, project_id)
    job = AnomalySettingsDryRunJob(
        project_id=project_id,
        ignore_overrides=ignore_overrides,
        weeks=2,
        window_start=EVAL_START,
        window_end=EVAL_END,
        saved_settings=saved,
        draft_settings={**saved, **(draft or {})},
        overrides_fingerprint="",
        status=status,
        **columns,
    )
    session.add(job)
    session.commit()
    return job


def run_job(
    factory: sessionmaker[Session],
    job_id: uuid.UUID,
    **kwargs: Any,
) -> AnomalySettingsDryRunJob:
    """Run the task body on its two sessions and return the finished row."""
    with factory() as job_session, factory() as score_session:
        dry_run.execute_dry_run(job_session, score_session, job_id, **kwargs)
    with factory() as session:
        return session.get(AnomalySettingsDryRunJob, job_id, populate_existing=True)  # type: ignore[return-value]


def run_new_job(
    factory: sessionmaker[Session],
    project_id: uuid.UUID,
    *,
    draft: dict[str, Any] | None = None,
    ignore_overrides: bool = False,
    **kwargs: Any,
) -> AnomalySettingsDryRunJob:
    with factory() as session:
        job = add_job(session, project_id, draft=draft, ignore_overrides=ignore_overrides)
        job_id = job.id
    return run_job(factory, job_id, **kwargs)
