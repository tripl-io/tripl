"""PagerDuty: resolve the incidents a delivery triggered once tripl closes them.

Every other channel is fire-and-forget: a message goes out and the incident's
later life — acknowledged, resolved, closed because the scope stopped firing —
stays inside tripl. PagerDuty is different in kind. What it holds is an open
INCIDENT that pages someone until it is resolved, so a channel that only ever
triggers would leave every page open forever and push the operator into
resolving each one twice. That is why this module exists: a small
task that sends ``event_action: "resolve"`` when tripl itself considers the
incident over.

The join with the trigger side (``outbound.pagerduty``) is the ``dedup_key``.
It is derived from the incident handle tripl already has —
``AlertDeliveryItem.correlation_group_id``,
one rule x scope x direction (``dispatch._correlation_group_id``) — so every
delivery for the same ongoing incident updates ONE PagerDuty incident rather
than opening a new one per collection, and the resolve can name it without any
state of its own beyond what the delivery recorded.

Recorded where: ``payload_snapshot["pagerduty_dedup_keys"]`` on the delivery
that triggered, committed after each accepted event, exactly as the Jira and
Linear branches commit their external issue id before ``status=sent`` — so a
worker killed mid-send does not re-trigger on the re-run. The resolve half
writes ``payload_snapshot["pagerduty_resolved_keys"]`` the same way, which is
what makes an Inbox Resolve followed by the automatic close send ONE resolve.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tripl.alerting_validation import validate_pagerduty_routing_key
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.project import Project
from tripl.outbound.channels import decrypt_secret
from tripl.outbound.pagerduty import (
    DEDUP_KEYS_SNAPSHOT_KEY,
    RESOLVED_KEYS_SNAPSHOT_KEY,
    pagerduty_dedup_key,
    recorded_keys,
    resolve_event,
    send_pagerduty_event,
)
from tripl.services.alerting.guards import assert_egress_allowed

logger = logging.getLogger(__name__)

# Two places decide an incident is over: the collection that finds a scope no
# longer firing (``dispatch._prepare_alert_deliveries`` closing an
# ``AlertRuleState``) and a person pressing Resolve in the Inbox
# (``_alerting_deliveries._apply_inbox_action_to_state``). Neither may be held
# up by PagerDuty, and neither should page anyone's phone about a decision that
# then rolled back — so both only insert the task row into their own transaction.

# Registered in ``worker.tasks.alerts`` (which the worker app loads); named here
# so the API side can publish it without importing the worker task graph.
RESOLVE_TASK_NAME = "tripl.worker.tasks.alerts.resolve_pagerduty_incidents"


def _triggered_here(project_id: uuid.UUID, group_ids: Iterable[uuid.UUID]) -> Any:
    """EXISTS: a PagerDuty delivery of this project carries one of these ids.

    Any status: a failed or still-running delivery may already have paged.

    The cheap filter that keeps every other project — and every close that
    never reached PagerDuty, which is nearly all of them — from publishing a
    task at all. The task re-checks everything that matters (enabled, demo,
    already resolved) when it runs.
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
    """Sync (worker) side: resolve these incidents atomically with this transaction."""
    ids = sorted(set(group_ids), key=str)
    if not ids or not session.execute(_triggered_here(project_id, ids)).scalar():
        return
    from tripl.worker.queue import enqueue_in_tx_sync

    org_id = session.scalar(select(Project.organization_id).where(Project.id == project_id))
    with session.begin_nested():
        enqueue_in_tx_sync(
            session,
            RESOLVE_TASK_NAME,
            str(project_id),
            [str(group_id) for group_id in ids],
            organization_id=org_id,
        )


async def queue_pagerduty_resolves_async(
    session: AsyncSession, project_id: uuid.UUID, group_ids: Iterable[uuid.UUID]
) -> None:
    """Async (API) side of :func:`queue_pagerduty_resolves`."""
    ids = sorted(set(group_ids), key=str)
    if not ids or not await session.scalar(_triggered_here(project_id, ids)):
        return
    from tripl.worker.queue import enqueue_in_tx

    org_id = await session.scalar(select(Project.organization_id).where(Project.id == project_id))
    async with session.begin_nested():
        await enqueue_in_tx(
            session,
            RESOLVE_TASK_NAME,
            str(project_id),
            [str(group_id) for group_id in ids],
            organization_id=org_id,
        )


def resolve_incidents(
    session: Session,
    *,
    project_id: uuid.UUID,
    group_ids: Sequence[uuid.UUID],
) -> dict[str, int]:
    """Send one ``resolve`` per (destination, incident) that was triggered and is open.

    Best effort throughout: every failure is logged and the next key is tried,
    because the incident is already closed in tripl and nothing here can or
    should undo that. A destination that is disabled, or on a demo project, is
    skipped — the same two rules every outbound send obeys.
    """
    project = session.get(Project, project_id)
    wanted = {pagerduty_dedup_key(group_id) for group_id in group_ids}
    deliveries = (
        session.execute(
            select(AlertDelivery)
            .join(AlertDestination, AlertDestination.id == AlertDelivery.destination_id)
            .where(
                AlertDelivery.project_id == project_id,
                AlertDelivery.channel == AlertDestinationType.pagerduty.value,
                AlertDestination.enabled.is_(True),
                exists().where(
                    AlertDeliveryItem.delivery_id == AlertDelivery.id,
                    AlertDeliveryItem.correlation_group_id.in_(list(group_ids)),
                ),
            )
            # One order for the row locks taken below.
            .order_by(AlertDelivery.id)
        )
        .scalars()
        .all()
    )
    # destination -> dedup key -> the deliveries that triggered it and are open.
    open_keys: dict[uuid.UUID, dict[str, list[AlertDelivery]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for delivery in deliveries:
        resolved = set(recorded_keys(delivery.payload_snapshot, RESOLVED_KEYS_SNAPSHOT_KEY))
        for key in recorded_keys(delivery.payload_snapshot, DEDUP_KEYS_SNAPSHOT_KEY):
            if key in wanted and key not in resolved:
                open_keys[delivery.destination_id][key].append(delivery)

    sent = failed = skipped = 0
    for destination_id, keys in open_keys.items():
        destination = session.get(AlertDestination, destination_id)
        if destination is None:
            continue
        try:
            assert_egress_allowed(destination, project)
            routing_key = validate_pagerduty_routing_key(
                decrypt_secret(destination.pagerduty_routing_key_encrypted)
            )
        except ValueError:
            logger.warning(
                "Skipping PagerDuty resolve for destination %s: not sendable", destination_id
            )
            skipped += len(keys)
            continue
        for dedup_key, carriers in keys.items():
            try:
                send_pagerduty_event(
                    resolve_event(routing_key=routing_key, dedup_key=dedup_key),
                    routing_key=routing_key,
                )
            except Exception:  # best effort; the close stands
                logger.warning(
                    "PagerDuty resolve failed for destination %s, key %s",
                    destination_id,
                    dedup_key,
                    exc_info=True,
                )
                failed += 1
                continue
            for delivery in carriers:
                # A send of this delivery may still be writing its snapshot.
                session.refresh(delivery, ["payload_snapshot"], with_for_update=True)
                snapshot = dict(delivery.payload_snapshot or {})
                snapshot[RESOLVED_KEYS_SNAPSHOT_KEY] = [
                    *recorded_keys(snapshot, RESOLVED_KEYS_SNAPSHOT_KEY),
                    dedup_key,
                ]
                delivery.payload_snapshot = snapshot
            # Per key, as the trigger side commits per event: a worker killed
            # half-way through does not resolve the finished half twice.
            session.commit()
            sent += 1
    return {"sent": sent, "failed": failed, "skipped": skipped}
