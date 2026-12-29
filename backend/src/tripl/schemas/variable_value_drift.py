import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from tripl.models.domain_enums import SchemaDriftStatus
from tripl.schemas.drift_action import DriftActionRequest

VariableValueDriftAcceptScope = Literal["global", "event"]


class VariableValueDriftResponse(BaseModel):
    id: uuid.UUID
    variable_id: uuid.UUID
    variable_name: str
    event_id: uuid.UUID
    event_name: str
    scan_config_ids: list[uuid.UUID] = Field(
        default=[],
        description=(
            "Scan configurations that saw values of this drift which are still "
            "undocumented, however long ago. An alert rule bound to a scan matches "
            "the drift for 30 days after that scan last saw it."
        ),
    )
    observed_values: list[str] = []
    status: SchemaDriftStatus = SchemaDriftStatus.open
    resolution_note: str | None = None
    snoozed_until: datetime | None = None
    resolved_at: datetime | None = None
    resolved_by: uuid.UUID | None = None
    detected_at: datetime

    model_config = {"from_attributes": True}


class VariableValueDriftListResponse(BaseModel):
    items: list[VariableValueDriftResponse]
    total: int


class VariableValueDriftActionRequest(DriftActionRequest):
    # accept only: "global" appends the novel values to the variable's
    # allowed_values; "event" appends to (or creates) the per-event override,
    # seeded from the currently effective documented list.
    scope: VariableValueDriftAcceptScope = "global"
