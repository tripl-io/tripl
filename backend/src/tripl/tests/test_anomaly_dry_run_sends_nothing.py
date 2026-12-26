"""A detector settings dry run sends no alert and queues no alert task (tripl-1m41)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.alert_delivery import AlertDelivery
from tripl.models.notification import Notification
from tripl.models.worker_queue import WorkerJob
from tripl.tests._anomaly_dry_run_support import run_new_job, seeded_database
from tripl.tests._queued_jobs import worker_queue_session
from tripl.tests._scoring_series import _Fixture
from tripl.worker.tasks import alert_owner_notify, alerts
from tripl.worker.tasks.metrics import dispatch


@pytest.fixture(scope="module")
def seeded(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[sessionmaker[Session], _Fixture]]:
    yield from seeded_database(tmp_path_factory)


def test_no_alert_notification_or_task_is_reached(
    seeded: tuple[sessionmaker[Session], _Fixture],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory, fixture = seeded

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the dry run reached an alerting path")

    monkeypatch.setattr(dispatch, "_prepare_alert_deliveries", refuse)
    monkeypatch.setattr(alert_owner_notify, "enqueue_owner_notifications", refuse)
    monkeypatch.setattr(alerts.send_alert_delivery, "delay", refuse)
    monkeypatch.setattr(alert_owner_notify.notify_owners, "delay", refuse)
    job = run_new_job(factory, fixture.config.project_id, draft={"sigma_threshold": 30.0})

    assert job.status == "completed", job.error_message
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(AlertDelivery)) == 0
        assert session.scalar(select(func.count()).select_from(Notification)) == 0
        assert session.scalar(select(func.count()).select_from(WorkerJob)) == 0
    with worker_queue_session() as session:
        assert session.scalar(select(func.count()).select_from(WorkerJob)) == 0
