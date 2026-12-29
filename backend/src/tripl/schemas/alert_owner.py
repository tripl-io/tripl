"""Owner routing payloads.

Kept in its own module so ``schemas/alerting.py`` and
``schemas/event_metric.py`` share them without importing each other.
"""

import uuid

from pydantic import BaseModel, Field


class AlertOwnerRef(BaseModel):
    """An owner of the affected event type or catalog metric, for display.

    Only current project members are listed. ``name`` falls back to the local
    part of the address, never to the whole address.
    """

    user_id: uuid.UUID
    name: str


class AskedOwner(AlertOwnerRef):
    """Result of asking one owner to look at an incident or signal."""

    told: bool
    reason: str | None = None


class NotifyOwnersResponse(BaseModel):
    """What a manual "Notify owners" did: one row per owner."""

    owners: list[AskedOwner] = Field(default_factory=list)
