"""A blocked organization's backlog never hides another organization's ready job."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from tripl.models.base import Base
from tripl.models.worker_queue import (
    JOB_STATUS_CANCELLED,
    JOB_STATUS_RUNNING,
    LANE_WAREHOUSE,
    WorkerJob,
)
from tripl.worker.supervisor import claim_next_job

_NOW = datetime(2026, 1, 1, tzinfo=UTC)
_TASK = "tripl.tests.fairness"


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[Base.metadata.tables["worker_jobs"]])
    with Session(engine, expire_on_commit=False) as db:
        yield db
    engine.dispose()


def _job(org: uuid.UUID | None, *, minutes_ago: int, **values: object) -> WorkerJob:
    return WorkerJob(
        task_name=_TASK,
        lane=LANE_WAREHOUSE,
        organization_id=org,
        run_at=_NOW - timedelta(minutes=minutes_ago),
        **values,
    )


def _claim(session: Session) -> WorkerJob | None:
    return claim_next_job(
        session,
        worker_id="w",
        lane=LANE_WAREHOUSE,
        registered_tasks={_TASK},
        now=_NOW,
        lease_seconds=60,
        max_warehouse_per_org=1,
    )


@pytest.mark.parametrize("waiting_org", [uuid.uuid4(), None], ids=["other_org", "no_org"])
@pytest.mark.parametrize(
    ("blocked_orgs", "queued_per_org"), [(1, 1), (1, 40), (40, 1)], ids=["1x1", "1x40", "40x1"]
)
def test_job_behind_capped_organizations_is_claimed(
    session: Session, blocked_orgs: int, queued_per_org: int, waiting_org: uuid.UUID | None
) -> None:
    for org in [uuid.uuid4() for _ in range(blocked_orgs)]:
        session.add(_job(org, minutes_ago=90, status=JOB_STATUS_RUNNING))
        session.add_all(_job(org, minutes_ago=60) for _ in range(queued_per_org))
    waiting = _job(waiting_org, minutes_ago=1)
    session.add(waiting)
    session.commit()

    claimed = _claim(session)

    assert claimed is not None
    assert claimed.id == waiting.id
    # Only capped organizations are left, so the claim ends empty instead of spinning.
    assert _claim(session) is None


def test_job_behind_expired_backlog_is_claimed(session: Session) -> None:
    org = uuid.uuid4()
    session.add_all(
        _job(org, minutes_ago=60, expires_at=_NOW - timedelta(days=2)) for _ in range(40)
    )
    live = _job(org, minutes_ago=1)
    session.add(live)
    session.commit()

    claimed = _claim(session)

    assert claimed is not None
    assert claimed.id == live.id
    cancelled = session.scalars(
        select(WorkerJob.id).where(WorkerJob.status == JOB_STATUS_CANCELLED)
    ).all()
    assert len(cancelled) == 40
