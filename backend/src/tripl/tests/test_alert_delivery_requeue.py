"""The reaper: a pending delivery no job is going to send is redispatched, within a bound."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from tripl.jobs.catalog import SEND_ALERT_DELIVERY, SEND_ALERT_DIGEST
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.organization import Organization
from tripl.models.project import Project
from tripl.models.worker_queue import WorkerJob
from tripl.services.alerting.send_queue import (
    MAX_DISPATCH_ATTEMPTS,
    STRANDED_DELIVERY_MINUTES,
    queue_delivery,
    queue_digest,
)
from tripl.tests._factories import AlertWorld, make_alert_world, make_delivery
from tripl.tests._queued_jobs import take_worker_queued
from tripl.worker.tasks import maintenance

type Factory = sessionmaker[Session]

# Fixed, so rows minted equally long ago share a ``created_at`` as one flush's do.
_NOW = datetime.now(UTC)
_STALE = timedelta(minutes=STRANDED_DELIVERY_MINUTES + 5)


def _pending(
    session: Session,
    world: AlertWorld,
    *,
    minted: timedelta = _STALE,
    written: timedelta | None = None,
    digest: bool = False,
    status: str = "pending",
    dispatch_attempts: int = 0,
    error_message: str | None = None,
) -> AlertDelivery:
    """A delivery minted, and last written, that long ago."""
    return make_delivery(
        session,
        world,
        status=status,
        created_at=_NOW - minted,
        updated_at=_NOW - (minted if written is None else written),
        payload_snapshot={"digest": True} if digest else {},
        dispatch_attempts=dispatch_attempts,
        error_message=error_message,
    )


def _single(factory: Factory) -> list[str]:
    return [args[0] for args in take_worker_queued(SEND_ALERT_DELIVERY, factory)]


def _digests(factory: Factory) -> list[set[str]]:
    return [set(args[0]) for args in take_worker_queued(SEND_ALERT_DIGEST, factory)]


@pytest.mark.parametrize("channel", ["slack", "email", "telegram", "webhook"])
def test_stranded_digest_members_go_back_out_as_one_message_where_that_is_possible(
    sync_session_factory: Factory, channel: str
) -> None:
    with sync_session_factory() as session:
        world = make_alert_world(session, channel=channel)
        flush = [_pending(session, world, digest=True) for _ in range(2)]
        earlier = _pending(session, world, digest=True, minted=_STALE * 2)
        alone = _pending(session, world)
        session.commit()
        together, apart = {str(row.id) for row in flush}, {str(earlier.id), str(alone.id)}

    assert maintenance.requeue_stranded_alert_deliveries.run()["requeued"] == 4

    if channel in ("slack", "email"):
        assert sorted(_digests(sync_session_factory), key=len) == [{str(earlier.id)}, together]
        assert _single(sync_session_factory) == [str(alone.id)]
    else:
        assert _digests(sync_session_factory) == []
        assert set(_single(sync_session_factory)) == together | apart


def test_only_a_pending_row_untouched_past_the_horizon_is_redispatched(
    sync_session_factory: Factory,
) -> None:
    with sync_session_factory() as session:
        world = make_alert_world(session, channel="webhook")
        stranded = _pending(session, world, dispatch_attempts=1)
        _pending(session, world, minted=timedelta())
        # Flipped back to pending by the Inbox Retry a moment ago.
        _pending(session, world, written=timedelta())
        _pending(session, world, status="sent")
        # Final, whatever its error says: the send job retries what can be retried.
        _pending(session, world, status="failed", error_message="read timed out")
        session.commit()

    result = maintenance.requeue_stranded_alert_deliveries.run()

    assert (result["requeued"], result["exhausted"]) == (1, 0)
    assert _single(sync_session_factory) == [str(stranded.id)]
    with sync_session_factory() as session:
        row = session.get_one(AlertDelivery, stranded.id)
        assert (row.status, row.dispatch_attempts) == ("pending", 2)


@pytest.mark.parametrize("known_error", [None, "read timed out"])
def test_a_row_out_of_attempts_is_marked_failed_and_keeps_its_cause(
    sync_session_factory: Factory, known_error: str | None
) -> None:
    with sync_session_factory() as session:
        delivery = _pending(
            session,
            make_alert_world(session, channel="webhook"),
            dispatch_attempts=MAX_DISPATCH_ATTEMPTS,
            error_message=known_error,
        )
        session.commit()

    result = maintenance.requeue_stranded_alert_deliveries.run()

    assert (result["requeued"], result["exhausted"]) == (0, 1)
    assert _single(sync_session_factory) == []
    with sync_session_factory() as session:
        row = session.get_one(AlertDelivery, delivery.id)
        assert row.status == "failed"
        assert (known_error or "exhausted") in (row.error_message or "")


@pytest.mark.parametrize("attempts", [0, MAX_DISPATCH_ATTEMPTS])
@pytest.mark.parametrize("job_status", ["queued", "running"])
@pytest.mark.parametrize("digest", [False, True])
def test_a_row_with_a_live_send_job_is_left_to_it(
    sync_session_factory: Factory, digest: bool, job_status: str, attempts: int
) -> None:
    """A backlog makes a row old, not stranded: it must not spend its budget waiting."""
    with sync_session_factory() as session:
        world = make_alert_world(session, channel="slack")
        delivery = _pending(session, world, digest=digest, dispatch_attempts=attempts)
        if digest:
            queue_digest(
                session,
                [delivery.id],
                destination_id=delivery.destination_id,
                created_at=delivery.created_at,
            )
        else:
            queue_delivery(session, delivery.id)
        session.execute(update(WorkerJob).values(status=job_status))
        session.commit()

    result = maintenance.requeue_stranded_alert_deliveries.run()

    assert (result["requeued"], result["exhausted"]) == (0, 0)
    with sync_session_factory() as session:
        row = session.get_one(AlertDelivery, delivery.id)
        assert (row.status, row.dispatch_attempts) == ("pending", attempts)


@pytest.mark.parametrize("job_status", ["failed", "succeeded", "cancelled"])
def test_a_row_whose_job_ended_without_an_outcome_is_redispatched(
    sync_session_factory: Factory, job_status: str
) -> None:
    with sync_session_factory() as session:
        delivery = _pending(session, make_alert_world(session, channel="slack"))
        queue_delivery(session, delivery.id)
        session.execute(update(WorkerJob).values(status=job_status))
        session.commit()

    assert maintenance.requeue_stranded_alert_deliveries.run()["requeued"] == 1
    assert _single(sync_session_factory) == [str(delivery.id)] * 2


@pytest.mark.parametrize("attempts", [0, MAX_DISPATCH_ATTEMPTS])
def test_a_suspended_organizations_rows_wait_until_it_is_active(
    sync_session_factory: Factory, attempts: int
) -> None:
    with sync_session_factory() as session:
        world = make_alert_world(session, channel="slack")
        delivery = _pending(session, world, dispatch_attempts=attempts)
        org_id = session.get_one(Project, world.project.id).organization_id
        set_org = update(Organization).where(Organization.id == org_id)
        session.execute(set_org.values(status="suspended"))
        session.commit()

    result = maintenance.requeue_stranded_alert_deliveries.run()
    assert (result["requeued"], result["exhausted"]) == (0, 0)
    with sync_session_factory() as session:
        assert session.get_one(AlertDelivery, delivery.id).status == "pending"
        session.execute(set_org.values(status="active"))
        session.commit()

    result = maintenance.requeue_stranded_alert_deliveries.run()
    assert (result["requeued"], result["exhausted"]) == ((0, 1) if attempts else (1, 0))


def test_is_transient_send_error_classifies_persisted_error_text() -> None:
    from tripl.worker.tasks._errors import is_transient_send_error

    assert is_transient_send_error("urlopen error [Errno 101] Network is unreachable")
    # Case-insensitive: the hint tuples are lowercase, urllib is not.
    assert is_transient_send_error("Connection Refused by peer")
    assert is_transient_send_error("read timed out")
    assert not is_transient_send_error("chat not found")
    assert not is_transient_send_error(None)
