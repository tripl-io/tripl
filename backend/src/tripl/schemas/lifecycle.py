"""Lifecycle enforcement payloads: sunset findings and successor adoption."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

LifecycleFindingKindValue = Literal["sunset_overdue", "successor_silent"]


class LifecycleFindingResponse(BaseModel):
    """One sunset-watch finding on a deprecated main-branch event.

    ``related_event_id`` and ``successor_volume_7d`` are set for
    ``successor_silent``. ``volume_24h`` is set for ``sunset_overdue``.
    ``resolved_at`` is ``None`` while the finding remains open.
    """

    id: uuid.UUID
    event_id: uuid.UUID
    event_name: str
    kind: LifecycleFindingKindValue
    related_event_id: uuid.UUID | None = None
    related_event_name: str | None = None
    first_seen_at: datetime
    last_seen_at: datetime
    resolved_at: datetime | None = None
    volume_24h: int | None = None
    successor_volume_7d: int | None = None


class LifecycleFindingListResponse(BaseModel):
    items: list[LifecycleFindingResponse]
    total: int


class EventMigrationSide(BaseModel):
    event_id: uuid.UUID
    name: str
    #: Volume over the last 7 days divided by 7. A bucket straddling the
    #: window's start counts only the fraction of it inside the window.
    daily_avg_7d: float


class EventMigrationResponse(BaseModel):
    """Successor adoption comparing daily volumes of a retired event and its replacement.

    ``ratio`` is ``new.daily_avg_7d / old.daily_avg_7d`` (above 1 once the
    successor overtakes the old event), or ``None`` when the old event had zero
    volume in the window.
    """

    old: EventMigrationSide
    new: EventMigrationSide
    ratio: float | None = None
