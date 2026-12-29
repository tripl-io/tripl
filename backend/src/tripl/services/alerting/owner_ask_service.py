"""Manual "Notify owners now" action for an incident or unrouted signal.

Writes ``mention`` notifications (actor = the editor who clicked) to the owners
of the incident's headline item or the signal, honouring mutes and a 10-minute
per-target cooldown. Does not commit; the route's audit call commits.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tripl.alert_templates import percent_delta_of
from tripl.models.alert_delivery_item import AlertDeliveryItem, trim_scope_name
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.notification import Notification, NotificationKind
from tripl.models.project import Project
from tripl.models.user import User
from tripl.schemas.alert_owner import AskedOwner, NotifyOwnersResponse
from tripl.schemas.event_metric import SignalTriageScope
from tripl.services.alerting import alert_owner_routing, alerting_deliveries, owner_notices
from tripl.services.notifications import already_told, notification_service, subscription_service
from tripl.services.notifications.subscription_service import EntityRef
from tripl.services.projects.project_links import project_link_slugs_sync, project_url
from tripl.services.projects.project_lookup import resolve_project
from tripl.services.signals.annotation_scope_names import PROJECT_TOTAL_NAME, resolve_scope_names
from tripl.services.signals.anomaly_attribution_service import _anomaly_in_project

MANUAL_NOTIFY_COOLDOWN = timedelta(minutes=10)


@dataclass(frozen=True)
class ManualNotifyResult:
    project: Project
    response: NotifyOwnersResponse
    # What the audit row calls the target.
    target_name: str


def _ask_owners_sync(
    session: Session,
    *,
    project: Project,
    headline: AlertDeliveryItem,
    scan_config_id: uuid.UUID | None,
    actor: User,
    incident_group_id: uuid.UUID | None,
) -> NotifyOwnersResponse:
    (owners,) = alert_owner_routing.resolve_owners_sync(
        session, project.id, [alert_owner_routing.owned_scope_of(headline)]
    )
    if not owners:
        return NotifyOwnersResponse(owners=[])

    slugs = project_link_slugs_sync(session, [project.id]).get(project.id)
    if slugs is None:
        return NotifyOwnersResponse(owners=[])

    already_told.lock_project_notices(session, project.id)
    ev_ref = alert_owner_routing.event_ref(headline)
    entity: EntityRef = ev_ref or owners[0].owned
    if incident_group_id is not None:
        url = project_url(*slugs, f"/alerting?incident={incident_group_id}")
    else:
        url = already_told.signal_url(*slugs, *entity, headline.bucket)

    now = datetime.now(UTC)
    # By URL alone: it names the incident or the signal, while an incident's headline,
    # and with it ``entity``, can change between two presses.
    recent = set(
        session.scalars(
            select(Notification.user_id).where(
                Notification.user_id.in_([owner.user_id for owner in owners]),
                Notification.project_id == project.id,
                Notification.kind == NotificationKind.mention.value,
                Notification.url == url,
                Notification.created_at >= now - MANUAL_NOTIFY_COOLDOWN,
            )
        ).all()
    )
    # One item, so every owner owns the same type or metric.
    muted = subscription_service.muted_user_ids_sync(session, owners[0].owned)
    if ev_ref is not None:
        muted |= subscription_service.muted_user_ids_sync(session, ev_ref)

    targets = [
        owner.user_id
        for owner in owners
        if owner.user_id != actor.id and owner.user_id not in muted and owner.user_id not in recent
    ]
    actor_name = alert_owner_routing.display_name(actor.name, actor.email)
    lines = owner_notices.item_lines(
        session, [headline], scan_config_id=scan_config_id, timezone=project.timezone
    )
    told = notification_service.notify_sync(
        session,
        project_id=project.id,
        kind=NotificationKind.mention.value,
        entity_type=entity[0],
        entity_id=entity[1],
        title=f"{actor_name} asks you to look at {headline.scope_name}",
        body=f"You own it.\n{lines}",
        url=url,
        actor_user_id=actor.id,
        user_ids=targets,
        honour_mute=False,
        now=now,
    )

    answers: list[AskedOwner] = []
    for owner in owners:
        if owner.user_id in told:
            answers.append(AskedOwner(user_id=owner.user_id, name=owner.name, told=True))
            continue
        if owner.user_id == actor.id:
            reason = "you are the one asking"
        elif owner.user_id in muted:
            reason = "muted notifications about this"
        elif owner.user_id in recent:
            reason = "asked less than 10 minutes ago"
        else:
            reason = "no longer in the project"
        answers.append(
            AskedOwner(user_id=owner.user_id, name=owner.name, told=False, reason=reason)
        )
    return NotifyOwnersResponse(owners=answers)


async def notify_incident_owners(
    session: AsyncSession,
    slug: str,
    correlation_group_id: uuid.UUID,
    actor: User,
) -> ManualNotifyResult:
    """Ask the owners of one inbox incident to look, now. Does not commit."""
    project = await resolve_project(session, slug)
    found = await alerting_deliveries.load_incident_items(
        session, project_id=project.id, correlation_group_id=correlation_group_id
    )
    if not found:
        raise HTTPException(status_code=404, detail="Alert correlation group not found")
    headline = alerting_deliveries.headline_item([item for item, _ in found])
    scan_config_id = next(scan_id for item, scan_id in found if item is headline)
    response = await session.run_sync(
        lambda s: _ask_owners_sync(
            s,
            project=project,
            headline=headline,
            scan_config_id=scan_config_id,
            actor=actor,
            incident_group_id=correlation_group_id,
        )
    )
    return ManualNotifyResult(project=project, response=response, target_name=headline.scope_name)


async def notify_signal_owners(
    session: AsyncSession,
    slug: str,
    data: SignalTriageScope,
    actor: User,
) -> ManualNotifyResult:
    """Ask the owners of one unrouted signal to look, now. Does not commit."""
    project = await resolve_project(session, slug)
    conditions = [
        MetricAnomaly.scope_type == data.scope_type.value,
        MetricAnomaly.scope_ref == data.scope_ref,
        MetricAnomaly.bucket == data.bucket,
    ]
    conditions.append(
        MetricAnomaly.scan_config_id == data.scan_config_id
        if data.scan_config_id is not None
        else MetricAnomaly.scan_config_id.is_(None)
    )
    candidate = await session.scalar(select(MetricAnomaly).where(*conditions).limit(1))
    anomaly = (
        await _anomaly_in_project(session, project.id, candidate.id)
        if candidate is not None
        else None
    )
    if anomaly is None:
        raise HTTPException(status_code=404, detail="Signal not found")

    scope = (str(anomaly.scope_type), anomaly.scope_ref)
    names = await resolve_scope_names(
        session, project.id, [scope], project_total_label=PROJECT_TOTAL_NAME
    )
    scope_name = trim_scope_name(names.get(scope) or " ".join(scope))
    # Transient item, never added to the session, used only to render the summary line.
    line_item = AlertDeliveryItem(
        id=uuid.uuid4(),
        scope_type=anomaly.scope_type,
        scope_ref=anomaly.scope_ref,
        scope_name=scope_name,
        event_type_id=anomaly.event_type_id,
        event_id=anomaly.event_id,
        bucket=anomaly.bucket,
        direction=anomaly.direction,
        actual_count=anomaly.actual_count,
        expected_count=anomaly.expected_count,
        absolute_delta=abs(anomaly.actual_count - anomaly.expected_count),
        percent_delta=percent_delta_of(anomaly.actual_count, anomaly.expected_count),
    )
    response = await session.run_sync(
        lambda s: _ask_owners_sync(
            s,
            project=project,
            headline=line_item,
            scan_config_id=anomaly.scan_config_id,
            actor=actor,
            incident_group_id=None,
        )
    )
    return ManualNotifyResult(project=project, response=response, target_name=scope_name)
