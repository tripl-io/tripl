import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from tripl.models.domain_enums import SchemaDriftStatus
from tripl.models.property_drift import PropertyDriftKind
from tripl.schemas.drift_action import DriftActionRequest


class PropertyDriftResponse(BaseModel):
    id: uuid.UUID
    variable_id: uuid.UUID
    variable_name: str
    event_id: uuid.UUID | None = None
    event_name: str | None = None
    scan_config_ids: list[uuid.UUID] = Field(
        default=[],
        description="Scan configurations that currently observe this drift.",
    )
    kind: PropertyDriftKind
    detail: dict[str, Any] = Field(
        default={},
        description="What the scan saw: presence_rate (and threshold) for new_property and"
        " missing_required; expected_type, observed_type and observed_schema for type_change."
        " For an object property whose sampled objects disagree with its sub-schema,"
        " type_change also carries nested_changes (each a path, a change of new_key,"
        " missing_required or type_change, and for a type change the expected and observed"
        " types), and observed_schema is the stored sub-schema with those changes applied."
        " A type_change row stays across scans and keeps their evidence: observed_type is the"
        " latest type that disagreed, observed_types every distinct one in first-seen order,"
        " scans_checked and scans_disagreed count the scans that checked the property since"
        " the row was opened and how many of them disagreed, last_disagreed is the ISO-8601"
        " UTC instant of the latest disagreeing scan, nested_changes is the union over those"
        " scans (one entry per path and change, at most 50), and observed_schema merges"
        " every scan's schema. When a finding turns from key changes into a whole-value"
        " type change or back, nested_changes, observed_schema and observed_types start"
        " again. Rows written before these keys existed lack them. A sample that mixed objects"
        " with other values sets mixed_sample, and its observed_types also names json for the"
        " objects.",
    )
    status: SchemaDriftStatus = SchemaDriftStatus.open
    resolution_note: str | None = None
    snoozed_until: datetime | None = None
    resolved_at: datetime | None = None
    resolved_by: uuid.UUID | None = None
    detected_at: datetime

    model_config = {"from_attributes": True}


class PropertyDriftListResponse(BaseModel):
    items: list[PropertyDriftResponse]
    total: int


class PropertyDriftActionRequest(DriftActionRequest):
    """Triage one property drift.

    ``accept`` changes the plan to match what the scan saw: a new property
    joins the event's property list, a missing one stops being required, and
    a type change retypes the variable to the observed type.
    """
