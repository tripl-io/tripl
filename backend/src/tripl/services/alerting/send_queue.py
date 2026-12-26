"""Which ``worker_jobs`` row sends an alert delivery.

A send job is inserted in the transaction that mints the delivery, under a key
derived from the delivery, so a delivery with a job still queued or running is
recognizable from the queue alone.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tripl.core.bucketing import to_utc
from tripl.core.id_chunks import chunked
from tripl.jobs.catalog import (
    RESOLVE_PAGERDUTY_INCIDENTS,
    SEND_ALERT_DELIVERY,
    SEND_ALERT_DIGEST,
)
from tripl.jobs.queue import enqueue_in_tx, enqueue_in_tx_sync
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestinationType
from tripl.models.project import Project
from tripl.models.worker_queue import JOB_STATUS_QUEUED, JOB_STATUS_RUNNING, WorkerJob

# How long an attempt holds its delivery, and how long a `pending` delivery
# without a job sits before the reaper redispatches it. One horizon, so the
# first redispatch is also the first claim that can win. Longer than the
# longest delay between two retries.
STRANDED_DELIVERY_MINUTES = 15
# Automatic attempts after the first, whether the send job's own retry or the
# reaper's redispatch: both count in ``dispatch_attempts``.
MAX_DISPATCH_ATTEMPTS = 5

# Slack and email send a whole delivery in one call, so several can share one
# message. ``worker.tasks.alert_digest_send`` says why no other channel can.
COMBINABLE_CHANNELS = frozenset(
    {AlertDestinationType.slack.value, AlertDestinationType.email.value}
)


def _delivery_key(delivery_id: uuid.UUID | str) -> str:
    return f"delivery:{delivery_id}"


def _digest_key(destination_id: uuid.UUID, created_at: datetime) -> str:
    # One flush mints its members in one transaction, so they share both parts.
    return f"digest:{destination_id}:{to_utc(created_at).isoformat()}"


def queue_delivery(session: Session, delivery_id: uuid.UUID | str) -> None:
    """Send one delivery once the caller's transaction commits."""
    enqueue_in_tx_sync(
        session, SEND_ALERT_DELIVERY, str(delivery_id), dedup_key=_delivery_key(delivery_id)
    )


async def queue_delivery_async(session: AsyncSession, delivery_id: uuid.UUID | str) -> None:
    """The request side of :func:`queue_delivery`."""
    await enqueue_in_tx(
        session, SEND_ALERT_DELIVERY, str(delivery_id), dedup_key=_delivery_key(delivery_id)
    )


def queue_digest(
    session: Session,
    delivery_ids: Sequence[uuid.UUID],
    *,
    destination_id: uuid.UUID,
    created_at: datetime,
) -> None:
    """Send one flush's deliveries as one message once the caller's transaction commits."""
    enqueue_in_tx_sync(
        session,
        SEND_ALERT_DIGEST,
        [str(delivery_id) for delivery_id in delivery_ids],
        dedup_key=_digest_key(destination_id, created_at),
    )


def with_live_job(session: Session, deliveries: Iterable[AlertDelivery]) -> Collection[uuid.UUID]:
    """The deliveries a queued or running job will still send."""
    keys = {
        delivery.id: {
            _delivery_key(delivery.id),
            _digest_key(delivery.destination_id, delivery.created_at),
        }
        for delivery in deliveries
    }
    live: set[str | None] = set()
    for chunk in chunked(sorted(set().union(*keys.values()))):
        live.update(
            session.scalars(
                select(WorkerJob.dedup_key).where(
                    WorkerJob.dedup_key.in_(chunk),
                    WorkerJob.status.in_((JOB_STATUS_QUEUED, JOB_STATUS_RUNNING)),
                )
            )
        )
    return {delivery_id for delivery_id, own in keys.items() if own & live}


def _pagerduty_triggered_here(project_id: uuid.UUID, group_ids: Iterable[uuid.UUID]) -> Any:
    """EXISTS: a PagerDuty delivery of this project carries one of these correlation groups.

    Any status on purpose: a failed or still-running delivery may already have paged.
    """
    return select(
        exists()
        .where(
            AlertDeliveryItem.delivery_id == AlertDelivery.id,
            AlertDeliveryItem.correlation_group_id.in_(list(group_ids)),
            AlertDelivery.project_id == project_id,
            AlertDelivery.channel == AlertDestinationType.pagerduty.value,
        )
        .correlate(None)
    )


def queue_pagerduty_resolves(
    session: Session, project_id: uuid.UUID, group_ids: Iterable[uuid.UUID]
) -> None:
    """Sync (worker) side: resolve these PagerDuty incidents atomically with this transaction.

    Only inserts the task row into the caller's transaction, so a rolled-back close
    resolves nothing and PagerDuty never holds up the caller.
    """
    ids = sorted(set(group_ids), key=str)
    if not ids or not session.execute(_pagerduty_triggered_here(project_id, ids)).scalar():
        return
    org_id = session.scalar(select(Project.organization_id).where(Project.id == project_id))
    with session.begin_nested():
        enqueue_in_tx_sync(
            session,
            RESOLVE_PAGERDUTY_INCIDENTS,
            str(project_id),
            [str(group_id) for group_id in ids],
            organization_id=org_id,
        )


async def queue_pagerduty_resolves_async(
    session: AsyncSession, project_id: uuid.UUID, group_ids: Iterable[uuid.UUID]
) -> None:
    """Async (API) side of :func:`queue_pagerduty_resolves`."""
    ids = sorted(set(group_ids), key=str)
    if not ids or not await session.scalar(_pagerduty_triggered_here(project_id, ids)):
        return
    org_id = await session.scalar(select(Project.organization_id).where(Project.id == project_id))
    async with session.begin_nested():
        await enqueue_in_tx(
            session,
            RESOLVE_PAGERDUTY_INCIDENTS,
            str(project_id),
            [str(group_id) for group_id in ids],
            organization_id=org_id,
        )
