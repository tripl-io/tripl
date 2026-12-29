"""Owner notices for sent alert deliveries, written to the notification centre.

Rules:
1. A rule with ``notify_owners`` writes one ``owner_alert`` notification per
   owner after its delivery is committed as ``sent``. The rule alone decides when.
2. It lists only items the owner has not muted (the item's event, or the
   type/metric they own) and does not already know about. Nothing left means no
   notice.
3. ``alert_delivery_items.told_user_ids`` records who knows of an item. It is
   the only new state: retry guard, "who was told", and what the scan pass reads.
4. "Already knows" = the same finding (overlapping buckets, same drift, same
   lifecycle event), or for a signal any centre notice about that thing in the
   last 6 hours. The same test applies in both orders.
5. Every writer takes one per-project lock BEFORE asking who knows, and holds it
   to commit.
6. Email follows personal settings with no special case. The button is a person
   asking a person, so it is a ``mention``.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.alert_templates import ALERT_MESSAGE_FORMAT_PLAIN
from tripl.alert_timeline import bucket_clock, item_last_bucket
from tripl.alerting_matching import SCOPE_METRIC
from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_rule import AlertRule
from tripl.models.notification import NotificationKind
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.services.alerting import alert_owner_routing
from tripl.services.alerting.alerting_rendering import (
    ItemFacts,
    build_items_text,
    resolve_bucket_intervals,
)
from tripl.services.alerting.candidates import load_metric_units
from tripl.services.notifications import already_told, notification_service, subscription_service
from tripl.services.notifications.subscription_service import EntityRef
from tripl.services.projects.project_links import project_link_slugs_sync, project_url

logger = logging.getLogger(__name__)

LISTED_ITEMS = 10


def item_lines(
    session: Session,
    items: Sequence[AlertDeliveryItem],
    *,
    scan_config_id: uuid.UUID | None,
    timezone: str | None,
) -> str:
    """``"Times are in <zone>."`` and one plain sentence per item, the first ten."""
    shown = list(items[:LISTED_ITEMS])
    scan = session.get(ScanConfig, scan_config_id) if scan_config_id is not None else None
    scan_interval = scan.interval if scan is not None else None
    intervals = resolve_bucket_intervals(session, shown, scan_interval)
    metric_refs = {item.scope_ref for item in shown if item.scope_type == SCOPE_METRIC}
    metric_units = load_metric_units(session, metric_refs) if metric_refs else {}
    clock = bucket_clock(shown, timezone, intervals)
    facts = {
        item.id: ItemFacts(
            metric_unit=(
                metric_units.get(item.scope_ref) if item.scope_type == SCOPE_METRIC else None
            ),
            bucket_interval=intervals.get(item.id),
        )
        for item in shown
    }
    text = build_items_text(
        shown,
        message_format=ALERT_MESSAGE_FORMAT_PLAIN,
        items_template="- ${summary_sentence}",
        facts=facts,
        clock=clock,
    )
    parts = [f"Times are in {clock.zone.key}.", text]
    remaining = len(items) - len(shown)
    if remaining > 0:
        parts.append(f"...and {remaining} more in tripl.")
    return "\n".join(parts)


def tell_owners(session: Session, delivery_id: uuid.UUID) -> None:
    """Tell the owners of a sent delivery's items. Call after its commit; never raises."""
    try:
        _tell_owners(session, delivery_id)
        session.commit()
    except Exception:  # includes SoftTimeLimitExceeded; sent delivery stays sent
        logger.exception("Owner notices failed for delivery %s", delivery_id)
        try:
            session.rollback()
        except Exception:
            logger.exception("Rollback after owner notices failure failed for %s", delivery_id)


def _collect_owner_items(
    session: Session,
    project_id: uuid.UUID,
    items: Sequence[AlertDeliveryItem],
    done: set[uuid.UUID],
    now: datetime,
) -> tuple[dict[uuid.UUID, list[tuple[AlertDeliveryItem, EntityRef]]], dict[uuid.UUID, set[str]]]:
    resolved = alert_owner_routing.resolve_owners_sync(
        session, project_id, [alert_owner_routing.owned_scope_of(item) for item in items]
    )
    muted_cache: dict[EntityRef, set[uuid.UUID]] = {}

    def muted_for(ref: EntityRef) -> set[uuid.UUID]:
        if ref not in muted_cache:
            muted_cache[ref] = subscription_service.muted_user_ids_sync(session, ref)
        return muted_cache[ref]

    pending: dict[uuid.UUID, list[tuple[AlertDeliveryItem, EntityRef]]] = {}
    to_record: dict[uuid.UUID, set[str]] = {}
    for item, owners in zip(items, resolved, strict=True):
        candidates = [owner for owner in owners if owner.user_id not in done]
        if not candidates:
            continue
        ev_ref = alert_owner_routing.event_ref(item)
        ev_muted = muted_for(ev_ref) if ev_ref is not None else set()
        known = already_told.who_knows_of(session, project_id, item, now)
        for owner in candidates:
            if owner.user_id in ev_muted or owner.user_id in muted_for(owner.owned):
                continue
            if owner.user_id in known:
                to_record.setdefault(item.id, set()).add(str(owner.user_id))
            else:
                pending.setdefault(owner.user_id, []).append((item, owner.owned))
    return pending, to_record


def _tell_owners(session: Session, delivery_id: uuid.UUID) -> None:
    delivery = session.get(AlertDelivery, delivery_id)
    if delivery is None or delivery.status != AlertDeliveryStatus.sent.value:
        return
    rule = session.get(AlertRule, delivery.rule_id)
    if rule is None or not rule.notify_owners:
        return
    project = session.get(Project, delivery.project_id)
    if project is None:
        return
    slugs = project_link_slugs_sync(session, [project.id]).get(project.id)
    if slugs is None:
        return

    already_told.lock_project_notices(session, project.id)
    items = list(
        session.scalars(
            select(AlertDeliveryItem)
            .where(AlertDeliveryItem.delivery_id == delivery.id)
            .order_by(AlertDeliveryItem.id)
            .execution_options(populate_existing=True)
        ).all()
    )
    if not items:
        return

    now = datetime.now(UTC)
    pending, to_record = _collect_owner_items(
        session, project.id, items, already_told.told_ids(items), now
    )

    url = project_url(*slugs, f"/alerting/{delivery.id}")
    for owner_id, entries in pending.items():
        ordered = sorted(
            entries,
            key=lambda pair: (item_last_bucket(pair[0]), str(pair[0].id)),
            reverse=True,
        )
        headline_item, headline_owned = ordered[0]
        owner_items = [item for item, _owned in ordered]
        entity = alert_owner_routing.event_ref(headline_item) or headline_owned
        title = (
            f"Alert: {headline_item.scope_name}"
            if len(owner_items) == 1
            else f"{len(owner_items)} alerts on what you own"
        )
        lines = item_lines(
            session,
            owner_items,
            scan_config_id=delivery.scan_config_id,
            timezone=project.timezone,
        )
        notified = notification_service.notify_sync(
            session,
            project_id=project.id,
            kind=NotificationKind.owner_alert.value,
            entity_type=entity[0],
            entity_id=entity[1],
            title=title,
            body=f'You own what the alert rule "{rule.name}" caught.\n{lines}',
            url=url,
            user_ids=[owner_id],
            now=now,
        )
        if owner_id in notified:
            for item in owner_items:
                to_record.setdefault(item.id, set()).add(str(owner_id))

    by_id = {item.id: item for item in items}
    for item_id, additions in to_record.items():
        item = by_id[item_id]
        item.told_user_ids = sorted({*item.told_user_ids, *additions})
