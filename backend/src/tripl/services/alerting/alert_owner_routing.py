"""Resolve alert scope owners for notifications and display.

Owned scopes resolve to ``EventTypeOwner`` rows (for ``event_type``, ``event``,
and any drift/release/lifecycle item carrying ``event_type_id`` or ``event_id``)
or ``MetricDefinition.owner_id`` (for ``metric``); ``project_total`` and
``source_freshness`` have no owner. Results are filtered to current project
members (``project_access.project_member_clause``).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tripl.models.domain_enums import MetricScopeType
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.event_type_owner import EventTypeOwner
from tripl.models.metric_definition import MetricDefinition
from tripl.models.subscription import SubscriptionEntityType
from tripl.models.user import User
from tripl.schemas.alert_owner import AlertOwnerRef
from tripl.services.notifications.subscription_service import EntityRef, as_uuid
from tripl.services.projects.project_access import project_member_clause

# Scopes that are about the whole project or a scan, never about something a
# person owns.
_UNOWNED_SCOPES = frozenset(
    {MetricScopeType.project_total.value, MetricScopeType.source_freshness.value}
)


@dataclass(frozen=True)
class OwnedScope:
    """What an alert item (or a signal) is about, as far as ownership goes."""

    scope_type: str
    scope_ref: str
    event_type_id: uuid.UUID | None = None
    event_id: uuid.UUID | None = None


@dataclass(frozen=True)
class OwnerContact:
    """One resolved owner and the entity (event type or metric) they own."""

    user_id: uuid.UUID
    name: str
    owned: EntityRef

    def as_ref(self) -> AlertOwnerRef:
        return AlertOwnerRef(user_id=self.user_id, name=self.name)


def owned_scope_of(row: Any) -> OwnedScope:
    """The ownership key of anything shaped like an alert item or a signal."""
    return OwnedScope(
        scope_type=str(row.scope_type),
        scope_ref=str(row.scope_ref),
        event_type_id=getattr(row, "event_type_id", None),
        event_id=getattr(row, "event_id", None),
    )


def display_name(name: str | None, email: str) -> str:
    """A person's name for an owners line: their name, else the address's local part."""
    if name and name.strip():
        return name.strip()
    return email.split("@", 1)[0]


def event_ref(item: Any) -> EntityRef | None:
    """The event subscription ref for ``item``, or ``None`` when it names no event."""
    event_id = getattr(item, "event_id", None)
    if event_id is None and str(getattr(item, "scope_type", "")) == MetricScopeType.event.value:
        event_id = as_uuid(getattr(item, "scope_ref", None))
    if event_id is None:
        return None
    return (SubscriptionEntityType.event.value, event_id)


@dataclass(frozen=True)
class _Target:
    event_type_id: uuid.UUID | None
    event_id: uuid.UUID | None
    metric_id: uuid.UUID | None


def _target_of(scope: OwnedScope) -> _Target:
    if scope.scope_type in _UNOWNED_SCOPES:
        return _Target(None, None, None)
    if scope.scope_type == MetricScopeType.metric.value:
        return _Target(None, None, as_uuid(scope.scope_ref))
    event_type_id = scope.event_type_id
    if event_type_id is None and scope.scope_type == MetricScopeType.event_type.value:
        event_type_id = as_uuid(scope.scope_ref)
    event_id = scope.event_id
    if event_id is None and scope.scope_type == MetricScopeType.event.value:
        event_id = as_uuid(scope.scope_ref)
    return _Target(event_type_id, None if event_type_id is not None else event_id, None)


def resolve_owners_sync(
    session: Session, project_id: uuid.UUID, scopes: Sequence[OwnedScope]
) -> list[list[OwnerContact]]:
    """Owners per scope, in ``scopes`` order, using at most four bulk statements."""
    targets = [_target_of(scope) for scope in scopes]

    event_ids = {target.event_id for target in targets if target.event_id is not None}
    type_of_event: dict[uuid.UUID, uuid.UUID] = {}
    if event_ids:
        event_rows = session.execute(
            select(Event.id, Event.event_type_id).where(
                Event.project_id == project_id, Event.id.in_(event_ids)
            )
        ).all()
        type_of_event = {event_id: type_id for event_id, type_id in event_rows}

    type_per_scope = [
        target.event_type_id
        if target.event_type_id is not None
        else (type_of_event.get(target.event_id) if target.event_id is not None else None)
        for target in targets
    ]
    type_ids = {type_id for type_id in type_per_scope if type_id is not None}
    metric_ids = {target.metric_id for target in targets if target.metric_id is not None}

    by_type: dict[uuid.UUID, list[OwnerContact]] = {}
    if type_ids:
        type_rows = session.execute(
            select(EventTypeOwner.event_type_id, User.id, User.name, User.email)
            .join(User, User.id == EventTypeOwner.user_id)
            .join(EventType, EventType.id == EventTypeOwner.event_type_id)
            .where(EventType.project_id == project_id, EventTypeOwner.event_type_id.in_(type_ids))
            .order_by(EventTypeOwner.created_at, User.id)
        ).all()
        for type_id, user_id, name, email in type_rows:
            by_type.setdefault(type_id, []).append(
                OwnerContact(
                    user_id=user_id,
                    name=display_name(name, email or ""),
                    owned=(SubscriptionEntityType.event_type.value, type_id),
                )
            )

    by_metric: dict[uuid.UUID, list[OwnerContact]] = {}
    if metric_ids:
        metric_rows = session.execute(
            select(MetricDefinition.id, User.id, User.name, User.email)
            .join(User, User.id == MetricDefinition.owner_id)
            .where(MetricDefinition.project_id == project_id, MetricDefinition.id.in_(metric_ids))
        ).all()
        for metric_id, user_id, name, email in metric_rows:
            by_metric.setdefault(metric_id, []).append(
                OwnerContact(
                    user_id=user_id,
                    name=display_name(name, email or ""),
                    owned=(SubscriptionEntityType.metric.value, metric_id),
                )
            )

    candidates = {
        contact.user_id
        for contacts in (*by_type.values(), *by_metric.values())
        for contact in contacts
    }
    eligible: set[uuid.UUID] = set()
    if candidates:
        eligible = set(
            session.scalars(
                select(User.id).where(
                    User.id.in_(candidates),
                    project_member_clause(User.id, project_id),
                )
            ).all()
        )

    result: list[list[OwnerContact]] = []
    for scope_type_id, target in zip(type_per_scope, targets, strict=True):
        seen: set[uuid.UUID] = set()
        owners: list[OwnerContact] = []
        pool = [
            *(by_type.get(scope_type_id, []) if scope_type_id is not None else []),
            *(by_metric.get(target.metric_id, []) if target.metric_id is not None else []),
        ]
        for contact in pool:
            if contact.user_id in seen or contact.user_id not in eligible:
                continue
            seen.add(contact.user_id)
            owners.append(contact)
        result.append(owners)
    return result


async def resolve_owners(
    session: AsyncSession, project_id: uuid.UUID, scopes: Sequence[OwnedScope]
) -> list[list[OwnerContact]]:
    """Owners per scope, for the API."""
    return await session.run_sync(resolve_owners_sync, project_id, scopes)


async def owner_refs_for(
    session: AsyncSession, project_id: uuid.UUID, rows: Iterable[Any]
) -> list[list[AlertOwnerRef]]:
    """Display owners for each item/signal-shaped row, in order."""
    scopes = [owned_scope_of(row) for row in rows]
    if not scopes:
        return []
    resolved = await resolve_owners(session, project_id, scopes)
    return [[contact.as_ref() for contact in owners] for owners in resolved]
