"""A minted delivery and its send job commit together, or neither exists.

A lost enqueue used to leave a ``pending`` delivery nothing was going to send.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.jobs.catalog import SEND_ALERT_DELIVERY
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_pending_item import AlertPendingItem
from tripl.models.worker_queue import WorkerJob
from tripl.tests import _alert_digests, _freshness_scans
from tripl.worker.tasks import alert_flush
from tripl.worker.tasks.metrics import dispatch, freshness_sweep

type Factory = sessionmaker[Session]


def _arrange_sweep(factory: Factory) -> None:
    with factory() as session:
        _freshness_scans._seed(
            session,
            last_event_age=timedelta(hours=6),
            last_collection_age=timedelta(hours=5),
        )


def _arrange_flush(factory: Factory) -> None:
    with factory() as session:
        config, _destination, _rule, event_type = _alert_digests._seed(
            session,
            cron=_alert_digests._ALWAYS_DUE,
            last_flushed_at=datetime.now(UTC) - timedelta(hours=2),
        )
        _alert_digests._fire_anomaly(session, config, event_type, actual=200)
        assert dispatch._prepare_alert_deliveries(session, config, scan_job_id=None) == []
        session.commit()


PATHS = pytest.mark.parametrize("path", ["sweep", "flush"])


def _run(path: str) -> None:
    if path == "sweep":
        freshness_sweep.sweep_overdue_sources.run()
    else:
        alert_flush.flush_due_alert_digests.run()


def _arrange(path: str, factory: Factory) -> None:
    (_arrange_sweep if path == "sweep" else _arrange_flush)(factory)


@PATHS
def test_the_send_job_is_queued_beside_its_delivery(
    sync_session_factory: Factory, path: str
) -> None:
    _arrange(path, sync_session_factory)
    _run(path)

    with sync_session_factory() as session:
        [delivery] = session.scalars(select(AlertDelivery)).all()
        [job] = session.scalars(select(WorkerJob)).all()
    assert (job.task_name, job.args_json) == (SEND_ALERT_DELIVERY.name, [str(delivery.id)])
    assert job.dedup_key == f"delivery:{delivery.id}"


@PATHS
def test_a_failed_enqueue_leaves_no_delivery_behind(
    sync_session_factory: Factory, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    _arrange(path, sync_session_factory)

    def down(*_args: object) -> None:
        raise ConnectionError("queue down")

    module = freshness_sweep if path == "sweep" else alert_flush
    with monkeypatch.context() as patch:
        patch.setattr(module, "queue_delivery", down)
        _run(path)

    with sync_session_factory() as session:
        assert session.scalar(select(func.count()).select_from(AlertDelivery)) == 0
        if path == "flush":
            # Still buffered, so the next tick ships it.
            assert session.scalar(select(func.count()).select_from(AlertPendingItem)) == 1

    _run(path)
    with sync_session_factory() as session:
        assert session.scalar(select(func.count()).select_from(AlertDelivery)) == 1
