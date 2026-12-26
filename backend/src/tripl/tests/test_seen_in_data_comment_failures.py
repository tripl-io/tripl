"""A "seen in data" comment that cannot be queued is reported against its own ticket."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import Session

from tripl.models.implementation_ticket import ImplementationTicket
from tripl.models.plan_branch import PlanBranch
from tripl.models.project import Project
from tripl.worker.tasks.metrics import collect
from tripl.worker.tasks.metrics.collect import _queue_seen_in_data_comments


def test_every_failed_comment_names_its_own_ticket(
    sync_session: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    project_id = uuid.uuid4()
    sync_session.add(Project(id=project_id, name="Shop", slug="shop", description=""))
    sync_session.flush()
    keys = ["PLAN-0", "PLAN-1", "UNRELATED"]
    branches = [PlanBranch(id=uuid.uuid4(), project_id=project_id, name=key) for key in keys]
    sync_session.add_all(branches)
    sync_session.flush()
    promoted = {uuid.uuid4(): project_id for _ in range(2)}
    tickets = [
        ImplementationTicket(
            id=uuid.uuid4(),
            project_id=project_id,
            branch_id=branch.id,
            tracker_type="jira",
            external_id=key,
            external_key=key,
            event_ids=event_ids,
        )
        for key, branch, event_ids in zip(
            keys,
            branches,
            [*([str(event_id)] for event_id in promoted), [str(uuid.uuid4())]],
            strict=True,
        )
    ]
    sync_session.add_all(tickets)
    sync_session.flush()

    def queue_down(*_args: object, **_kwargs: object) -> None:
        raise ConnectionError("queue unreachable")

    monkeypatch.setattr(collect, "enqueue_in_tx_sync", queue_down)
    seen_at = dict.fromkeys(promoted, datetime(2026, 5, 1, tzinfo=UTC))
    with caplog.at_level(logging.ERROR):
        _queue_seen_in_data_comments(sync_session, promoted, seen_at, seen_at)

    assert sorted(record.getMessage().rsplit(" ", 1)[1] for record in caplog.records) == sorted(
        str(ticket.id) for ticket in tickets[:2]
    )
