"""Event health score payloads.

Mirrored by ``frontend/src/types/health.ts``. Responses cover non-archived
events on the main plan. See ``services/events/health_score.py`` and
``services/events/health_weights.py``.
"""

import uuid
from datetime import date, datetime

from pydantic import BaseModel, Field

from tripl.services.events.health_weights import HealthComponentKey, HealthGrade


class HealthComponent(BaseModel):
    """One of the six components of an event health score.

    ``effective_weight`` is the renormalized percentage across applicable
    components (``None`` when excluded). ``points`` is
    ``effective_weight * value`` and sums to the event score up to rounding.
    """

    key: HealthComponentKey
    label: str
    weight: int
    applies: bool
    excluded_reason: str | None = None
    value: float | None = None
    effective_weight: float | None = None
    points: float | None = None
    detail: str
    counts: dict[str, int] = Field(default_factory=dict)


class EventHealth(BaseModel):
    event_id: uuid.UUID
    event_type_id: uuid.UUID
    name: str
    score: int
    grade: HealthGrade
    renormalized: bool
    excluded: list[HealthComponentKey]
    top_issue: str | None = None
    components: list[HealthComponent]


class EventHealthBrief(BaseModel):
    event_id: uuid.UUID
    name: str
    score: int
    grade: HealthGrade
    top_issue: str | None = None


class ComponentAverage(BaseModel):
    """Mean component value over the events it applies to (null when none)."""

    key: HealthComponentKey
    value: float | None = None
    applies_count: int


class EventHealthListResponse(BaseModel):
    items: list[EventHealth]
    computed_at: datetime


class EventTypeHealth(BaseModel):
    event_type_id: uuid.UUID
    score: int | None = None
    grade: HealthGrade | None = None
    scored_events: int
    healthy_count: int
    warning_count: int
    unhealthy_count: int
    component_averages: list[ComponentAverage]
    worst: list[EventHealthBrief]


class EventTypeHealthListResponse(BaseModel):
    items: list[EventTypeHealth]


class ProjectHealthTrendPoint(BaseModel):
    day: date
    score: int | None = None
    scored_events: int


class ProjectHealthResponse(BaseModel):
    score: int | None = None
    grade: HealthGrade | None = None
    scored_events: int
    healthy_count: int
    warning_count: int
    unhealthy_count: int
    component_averages: list[ComponentAverage]
    worst: list[EventHealthBrief]
    trend: list[ProjectHealthTrendPoint]
    previous_score: int | None = None
    computed_at: datetime
