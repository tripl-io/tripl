"""Shared deduplication and project-level locking for notifications and owner alerts.

One module answers "who already knows about this finding" in both directions:
whether a rule's owner notice can skip an owner already told by the notification
centre (or by another rule), and whether a notification producer can exclude an
owner already told by a sent delivery's ``told_user_ids``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tripl.alert_timeline import item_first_bucket, item_last_bucket
from tripl.core.bucketing import to_utc
from tripl.core.drift_activity import DRIFT_RETENTION_DAYS
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.domain_enums import MetricScopeType
from tripl.models.notification import Notification, NotificationKind
from tripl.models.subscription import SubscriptionEntityType
from tripl.services.notifications import notification_service
from tripl.services.notifications.subscription_service import as_uuid
from tripl.services.projects.project_links import project_url

# Query parameter carrying a signal's bucket on its notification URL.
SIGNAL_URL_PARAM = "signal"

# How far back "was this exact signal already announced" looks.
ALREADY_TOLD_WINDOW = timedelta(days=7)

# Query parameter carrying a property drift's id on its notification URL.
PROPERTY_DRIFT_URL_PARAM = "property_drift"

# A property drift stays open until triaged, so its dedup spans drift retention.
PROPERTY_DRIFT_TOLD_WINDOW = timedelta(days=DRIFT_RETENTION_DAYS)

# Scopes the centre announces as a signal, and those with a notification kind of their own.
_SIGNAL_SCOPES = frozenset(
    {MetricScopeType.event.value, MetricScopeType.event_type.value, MetricScopeType.metric.value}
)
_DRIFT_KINDS = frozenset({NotificationKind.property_drift.value, NotificationKind.lifecycle.value})


def _url_forms(url: str) -> tuple[str, ...]:
    """Return ``url`` plus its legacy org-less ``/p/...`` path for dedup matching."""
    if url.startswith("/o/"):
        _empty, _o, _org, rest = url.split("/", 3)
        return (url, f"/{rest}")
    return (url,)


def lock_project_notices(session: Session, project_id: uuid.UUID) -> None:
    """Make the writers of a project's notices take turns until commit.

    Call before asking who was told. No-op off PostgreSQL.
    """
    if session.get_bind().dialect.name != "postgresql":
        return
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"owner-notices:{project_id}"},
    )


def signal_url(
    org_slug: str,
    slug: str,
    entity_type: str,
    entity_id: uuid.UUID,
    bucket: datetime,
) -> str:
    """Relative org-qualified URL for a signal notification or ask."""
    path_scope = entity_type.replace("_", "-")
    stamp = to_utc(bucket).strftime("%Y-%m-%dT%H:%M:%SZ")
    return project_url(
        org_slug,
        slug,
        f"/monitoring/{path_scope}/{entity_id}?{SIGNAL_URL_PARAM}={stamp}",
    )


def already_told(
    session: Session,
    entity_type: str,
    entity_id: uuid.UUID,
    url: str,
    *,
    kind: str = NotificationKind.signal.value,
    since: datetime,
) -> frozenset[uuid.UUID]:
    """Return user ids already notified for this entity, kind, and URL since ``since``."""
    rows = session.scalars(
        select(Notification.user_id).where(
            Notification.entity_type == entity_type,
            Notification.entity_id == entity_id,
            Notification.kind == kind,
            Notification.created_at >= since,
            Notification.url.in_(_url_forms(url)),
        )
    )
    return frozenset(rows.all())


def told_ids(items: Iterable[AlertDeliveryItem]) -> set[uuid.UUID]:
    """The owners recorded on ``items``; ``owner_notices`` is the column's only writer."""
    return {uuid.UUID(raw) for item in items for raw in item.told_user_ids}


def told_by_deliveries(
    session: Session,
    project_id: uuid.UUID,
    scope_type: str,
    scope_ref: str,
    *,
    first: datetime,
    last: datetime,
    now: datetime,
    window: timedelta = ALREADY_TOLD_WINDOW,
    repeat_after: timedelta = timedelta(0),
) -> set[uuid.UUID]:
    """Owners recorded on a delivered item of this scope that overlaps ``first..last``,
    or was sent less than ``repeat_after`` ago.
    """
    first_utc = to_utc(first)
    last_utc = to_utc(last)
    now_utc = to_utc(now)
    rows = session.execute(
        select(AlertDeliveryItem, AlertDelivery.sent_at)
        .join(AlertDelivery, AlertDelivery.id == AlertDeliveryItem.delivery_id)
        .where(
            AlertDelivery.project_id == project_id,
            AlertDelivery.created_at >= now_utc - window,
            AlertDeliveryItem.scope_type == scope_type,
            AlertDeliveryItem.scope_ref == scope_ref,
        )
        .execution_options(populate_existing=True)
    ).all()
    recent_cutoff = now_utc - repeat_after

    def counts(item: AlertDeliveryItem, sent_at: datetime | None) -> bool:
        if item_first_bucket(item) <= last_utc and item_last_bucket(item) >= first_utc:
            return True
        return bool(repeat_after) and sent_at is not None and to_utc(sent_at) > recent_cutoff

    return told_ids(item for item, sent_at in rows if counts(item, sent_at))


def _centre_target(item: AlertDeliveryItem) -> tuple[str, str, uuid.UUID] | None:
    """The kind, entity type and id of the centre's own notice about ``item``, if any."""
    scope = str(item.scope_type)
    if scope in _DRIFT_KINDS:
        return (scope, SubscriptionEntityType.event.value, item.event_id) if item.event_id else None
    if scope not in _SIGNAL_SCOPES:
        return None
    own_id = {"event": item.event_id, "event_type": item.event_type_id}.get(scope)
    entity_id = own_id or as_uuid(item.scope_ref)
    return (NotificationKind.signal.value, scope, entity_id) if entity_id else None


def _names_bucket_in(query: dict[str, list[str]], first: datetime, last: datetime) -> bool:
    try:
        return first <= to_utc(datetime.fromisoformat(query[SIGNAL_URL_PARAM][0])) <= last
    except KeyError, ValueError:
        return False


def who_knows_of(
    session: Session,
    project_id: uuid.UUID,
    item: AlertDeliveryItem,
    now: datetime,
) -> set[uuid.UUID]:
    """Return user ids who already know of ``item`` via deliveries or the notification centre."""
    now_utc = to_utc(now)
    first = item_first_bucket(item)
    last = item_last_bucket(item)
    scope_type = str(item.scope_type)
    window = (
        PROPERTY_DRIFT_TOLD_WINDOW
        if scope_type == MetricScopeType.property_drift.value
        else ALREADY_TOLD_WINDOW
    )
    known = told_by_deliveries(
        session,
        project_id,
        scope_type,
        str(item.scope_ref),
        first=first,
        last=last,
        now=now_utc,
        window=window,
    )
    target = _centre_target(item)
    if target is None:
        return known
    kind, entity_type, entity_id = target
    since = min(now_utc - window, first)
    rows = session.execute(
        select(Notification.user_id, Notification.url, Notification.created_at).where(
            Notification.project_id == project_id,
            Notification.kind == kind,
            Notification.entity_type == entity_type,
            Notification.entity_id == entity_id,
            Notification.created_at >= since,
        )
    ).all()
    throttle_cutoff = now_utc - notification_service.SIGNAL_THROTTLE
    for user_id, url, created_at in rows:
        query = parse_qs(urlsplit(url).query)
        if kind == NotificationKind.lifecycle.value:
            same = True
        elif kind == NotificationKind.property_drift.value:
            same = query.get(PROPERTY_DRIFT_URL_PARAM) == [str(item.scope_ref)]
        else:
            same = to_utc(created_at) > throttle_cutoff or _names_bucket_in(query, first, last)
        if same:
            known.add(user_id)
    return known
