"""The scheduler rechecks for a live job under the config lock a manual trigger takes."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, event, insert, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import ORMExecuteState, Session, sessionmaker

from tripl.models import Base
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.tests.test_metrics_tasks import _create_scan_config
from tripl.worker.tasks.metrics import schedule


@pytest.fixture
def factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'schedule_lock.db'}")
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


@pytest.mark.parametrize("status", [None, ScanJobStatus.pending, ScanJobStatus.running])
def test_a_job_created_before_the_lock_was_granted_stops_the_dispatch(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, status: ScanJobStatus | None
) -> None:
    with factory() as session:
        config_id = _create_scan_config(session).id
    dispatched: list[object] = []
    monkeypatch.setattr(schedule, "_get_sync_session", factory)
    monkeypatch.setattr(
        schedule.collect_metrics, "apply_async", lambda **kwargs: dispatched.append(kwargs)
    )
    locks = 0

    def _manual_trigger_wins(state: ORMExecuteState) -> Any:
        nonlocal locks
        if "FOR NO KEY UPDATE" in str(state.statement.compile(dialect=postgresql.dialect())):
            locks += 1
            if status is not None:
                state.session.connection().execute(
                    insert(ScanJob).values(
                        id=uuid.uuid4(), scan_config_id=config_id, status=status.value
                    )
                )

    event.listen(Session, "do_orm_execute", _manual_trigger_wins)
    try:
        result = schedule.check_metrics_due.run()
    finally:
        event.remove(Session, "do_orm_execute", _manual_trigger_wins)

    expected = 1 if status is None else 0
    assert locks == 1
    assert (result, len(dispatched)) == ({"checked": 1, "dispatched": expected}, expected)
    with factory() as session:
        assert len(session.scalars(select(ScanJob)).all()) == 1
