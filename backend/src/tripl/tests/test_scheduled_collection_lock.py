"""The scheduler rechecks for a live job under the config lock a manual trigger takes."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import event, insert, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import ORMExecuteState, Session, sessionmaker

from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.tests._metrics_world import _create_scan_config
from tripl.worker.tasks.metrics import schedule


@pytest.mark.parametrize("status", [None, ScanJobStatus.pending, ScanJobStatus.running])
def test_a_job_created_before_the_lock_was_granted_stops_the_dispatch(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    status: ScanJobStatus | None,
) -> None:
    with sync_session_factory() as session:
        config_id = _create_scan_config(session).id
    dispatched: list[object] = []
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
    with sync_session_factory() as session:
        assert len(session.scalars(select(ScanJob)).all()) == 1
