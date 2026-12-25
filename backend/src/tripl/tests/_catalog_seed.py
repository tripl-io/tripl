"""Catalog rows a sync test needs only because other rows reference them."""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from tripl.models.event import Event
from tripl.models.event_type import EventType


def add_event_type(session: Session, project_id: uuid.UUID) -> EventType:
    name = f"type_{uuid.uuid4().hex[:8]}"
    event_type = EventType(
        id=uuid.uuid4(), project_id=project_id, name=name, display_name=name, description=""
    )
    session.add(event_type)
    session.flush()
    return event_type


def add_event(session: Session, project_id: uuid.UUID) -> Event:
    event = Event(
        id=uuid.uuid4(),
        project_id=project_id,
        event_type_id=add_event_type(session, project_id).id,
        name=f"event_{uuid.uuid4().hex[:8]}",
        description="",
    )
    session.add(event)
    session.flush()
    return event
