"""A blocked organization's backlog never hides another organization's ready job."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.models.worker_queue import (
    JOB_STATUS_CANCELLED,
    JOB_STATUS_RUNNING,
    LANE_WAREHOUSE,
    WorkerJob,
)
from tripl.worker.supervisor import claim_next_job

_NOW = datetime(2026, 1, 1, tzinfo=UTC)
_TASK = "tripl.tests.fairness"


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
    sync_session: Session, blocked_orgs: int, queued_per_org: int, waiting_org: uuid.UUID | None
) -> None:
    for org in [uuid.uuid4() for _ in range(blocked_orgs)]:
        sync_session.add(_job(org, minutes_ago=90, status=JOB_STATUS_RUNNING))
        sync_session.add_all(_job(org, minutes_ago=60) for _ in range(queued_per_org))
    waiting = _job(waiting_org, minutes_ago=1)
    sync_session.add(waiting)
    sync_session.commit()

    claimed = _claim(sync_session)

    assert claimed is not None
    assert claimed.id == waiting.id
    # Only capped organizations are left, so the claim ends empty instead of spinning.
    assert _claim(sync_session) is None


def test_job_behind_expired_backlog_is_claimed(sync_session: Session) -> None:
    org = uuid.uuid4()
    sync_session.add_all(
        _job(org, minutes_ago=60, expires_at=_NOW - timedelta(days=2)) for _ in range(40)
    )
    live = _job(org, minutes_ago=1)
    sync_session.add(live)
    sync_session.commit()

    claimed = _claim(sync_session)

    assert claimed is not None
    assert claimed.id == live.id
    cancelled = sync_session.scalars(
        select(WorkerJob.id).where(WorkerJob.status == JOB_STATUS_CANCELLED)
    ).all()
    assert len(cancelled) == 40
