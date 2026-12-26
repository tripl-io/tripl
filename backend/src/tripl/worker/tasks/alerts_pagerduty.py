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
from collections.abc import Sequence

from sqlalchemy import exists, select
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
