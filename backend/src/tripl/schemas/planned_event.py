from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field, model_validator

from tripl.models.domain_enums import AnomalyDirection, ChartAnnotationScopeType

PLANNED_EVENT_LABEL_MAX = 200
PLANNED_EVENT_DESCRIPTION_MAX = 2000


class PlannedEventCreate(BaseModel):
    """A window in which the project expects its numbers to move.

    ``direction`` set to ``None`` expects movement in either direction. Setting
    both ``scope_type`` and ``scope_ref`` to ``None`` covers the whole project.
    """

    label: str = Field(min_length=1, max_length=PLANNED_EVENT_LABEL_MAX)
    description: str | None = Field(default=None, max_length=PLANNED_EVENT_DESCRIPTION_MAX)
    starts_at: datetime
    ends_at: datetime
    direction: AnomalyDirection | None = None
    scope_type: ChartAnnotationScopeType | None = None
    scope_ref: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def _check_window_and_scope(self) -> PlannedEventCreate:
        if not self.label.strip():
            raise ValueError("label must not be blank")
        if self.starts_at.tzinfo is None or self.ends_at.tzinfo is None:
            raise ValueError("starts_at and ends_at must carry a timezone")
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be after starts_at")
        if (self.scope_type is None) != (self.scope_ref is None):
            raise ValueError("scope_type and scope_ref must both be provided or both be null")
        return self


class PlannedEventUpdate(BaseModel):
    """A partial edit; the merged event is validated as a whole by the route."""

    label: str | None = Field(default=None, min_length=1, max_length=PLANNED_EVENT_LABEL_MAX)
    description: str | None = Field(default=None, max_length=PLANNED_EVENT_DESCRIPTION_MAX)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    direction: AnomalyDirection | None = None
    scope_type: ChartAnnotationScopeType | None = None
    scope_ref: str | None = Field(default=None, min_length=1, max_length=120)


class PlannedEventResponse(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    label: str
    description: str | None
    starts_at: datetime
    ends_at: datetime
    direction: AnomalyDirection | None
    scope_type: ChartAnnotationScopeType | None
    scope_ref: str | None
    # ``manual`` or ``holiday`` (written by the project's holiday calendar,
    # which owns it: it cannot be edited or deleted by hand).
    source: str = "manual"
    created_by_user_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    # The series' name (event, event type, metric or scan), filled on the list
    # for the project-wide Annotations page; null when project-wide or when the
    # series no longer exists.
    scope_name: str | None = None

    model_config = {"from_attributes": True}


class SuggestedWindowResponse(BaseModel):
    starts_at: datetime
    ends_at: datetime

    model_config = {"from_attributes": True}


class PlannedWindowSuggestionResponse(BaseModel):
    """A recurring window people keep marking expected, proposed as planned events."""

    scope_type: ChartAnnotationScopeType
    scope_ref: str
    scope_name: str | None = None
    # 0 = Monday; UTC.
    weekday: int
    hour: int
    direction: AnomalyDirection | None
    verdict_count: int
    last_bucket: datetime
    note: str | None
    windows: list[SuggestedWindowResponse]

    model_config = {"from_attributes": True}
