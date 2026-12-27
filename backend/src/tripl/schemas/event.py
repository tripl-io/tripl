import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from tripl.models.event import EventStatus
from tripl.models.variable_value import VariableValueKind
from tripl.schemas.event_type import EventTypeBrief
from tripl.schemas.lifecycle import LifecycleFindingResponse
from tripl.schemas.not_null_update import reject_explicit_nulls


class EventFieldValueIn(BaseModel):
    field_definition_id: uuid.UUID
    value: str = Field(max_length=100_000)


# Max UTF-8 byte length of a stored meta value.
# ``uq_event_meta_value_event_meta_value`` indexes the value in a Postgres
# btree (2704-byte entry limit), so 2000 bytes leaves room for headers and UUIDs.
# Enforced in ``event_service._normalize_meta_values_against`` after
# ``link_template`` extraction rather than on raw input here.
META_VALUE_MAX_BYTES = 2000
# Loose character cap on raw input so pasted URLs wrapped in a
# ``link_template`` (up to 2000 chars in ``schemas/meta_field``) still reach
# normalization while bounding JSON and audit payloads.
_META_VALUE_MAX_PAYLOAD_CHARS = 8000


class EventMetaValueIn(BaseModel):
    meta_field_definition_id: uuid.UUID
    value: str = Field(max_length=_META_VALUE_MAX_PAYLOAD_CHARS)


class EventCreate(BaseModel):
    event_type_id: uuid.UUID
    name: str = Field(min_length=1, max_length=500)
    # Free-text label shown beside the identity; never part of it. Optional so
    # every existing client keeps working unchanged.
    title: str = Field("", max_length=500)
    description: str = ""
    status: EventStatus = EventStatus.draft
    sunset_at: datetime | None = None
    owner_id: uuid.UUID | None = None
    reviewed: bool = False
    metric_breakdown_columns: list[str] = []
    required_presence_threshold: float | None = Field(None, gt=0, le=1)
    tags: list[str] = []
    field_values: list[EventFieldValueIn] = []
    meta_values: list[EventMetaValueIn] = []

    @field_validator("metric_breakdown_columns")
    @classmethod
    def validate_metric_breakdown_columns(cls, value: list[str]) -> list[str]:
        return _normalize_metric_breakdown_columns(value)

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, value: list[str]) -> list[str]:
        return _normalize_tags(value)


# NOT NULL columns on ``Event`` that ``update_event`` assigns directly.
# Omitted intentionally: ``title`` (null clears to ``""``),
# ``metric_breakdown_columns`` (null normalizes to ``[]``), child collections
# (null leaves them unchanged), and nullable columns (null clears them).
_NOT_NULL_UPDATE_FIELDS = frozenset({"name", "description", "status", "reviewed"})


class EventUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=500)
    title: str | None = Field(None, max_length=500)
    description: str | None = None
    status: EventStatus | None = None
    sunset_at: datetime | None = None
    # The event that replaced this one. Documentation: nothing matches, collects
    # or counts coverage through it. Not on EventCreate — a brand-new event has
    # no predecessor to name.
    superseded_by_event_id: uuid.UUID | None = None
    owner_id: uuid.UUID | None = None
    reviewed: bool | None = None
    metric_breakdown_columns: list[str] | None = None
    # null restores the default threshold.
    required_presence_threshold: float | None = Field(None, gt=0, le=1)
    tags: list[str] | None = None
    field_values: list[EventFieldValueIn] | None = None
    meta_values: list[EventMetaValueIn] | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_explicit_nulls(cls, data: object) -> object:
        return reject_explicit_nulls(data, _NOT_NULL_UPDATE_FIELDS)

    @field_validator("metric_breakdown_columns")
    @classmethod
    def validate_metric_breakdown_columns(cls, value: list[str] | None) -> list[str]:
        # Explicit ``null`` clears breakdown columns to ``[]``. Omitting the
        # field leaves them unchanged via ``exclude_unset`` in ``update_event``.
        return _normalize_metric_breakdown_columns(value or [])

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return _normalize_tags(value)


# ``event_tags.name`` is ``String(100)``.
_TAG_MAX_LENGTH = 100


def _normalize_tags(value: list[str]) -> list[str]:
    """Lower-case, trim, deduplicate, and length-check event tags on write.

    Rejects tags over ``_TAG_MAX_LENGTH`` (``event_tags.name`` is
    ``String(100)``) rather than truncating, which could collide on
    ``uq_event_tag``. Reads in ``event_service`` still case-fold legacy rows.
    """
    normalized: list[str] = []
    seen: set[str] = set()
    for item in value:
        tag = item.strip().lower()
        if not tag:
            continue
        if len(tag) > _TAG_MAX_LENGTH:
            raise ValueError(f"Tag is longer than {_TAG_MAX_LENGTH} characters: '{tag[:40]}...'")
        if tag not in seen:
            normalized.append(tag)
            seen.add(tag)
    return normalized


def _normalize_metric_breakdown_columns(value: list[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for item in value:
        column = item.strip()
        if not column:
            continue
        if "." in column:
            raise ValueError("metric_breakdown_columns supports scalar columns only")
        if column not in seen:
            normalized.append(column)
            seen.add(column)
    return normalized


class EventBulkDelete(BaseModel):
    event_ids: list[uuid.UUID] = Field(min_length=1)


# ``events.status`` and ``events.reviewed`` are NOT NULL, and ``bulk_update_events``
# feeds this model's dump straight into ``update(...).values()``, so a null for
# either would reach the column. ``sunset_at`` and ``owner_id`` stay OUT of the
# set on purpose: they are nullable, and a null is the only way to clear them
# across a selection.
_BULK_NOT_NULL_UPDATE_FIELDS = frozenset({"status", "reviewed"})


class EventBulkUpdate(BaseModel):
    event_ids: list[uuid.UUID] = Field(min_length=1)
    status: EventStatus | None = None
    sunset_at: datetime | None = None
    owner_id: uuid.UUID | None = None
    reviewed: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_explicit_nulls(cls, data: object) -> object:
        return reject_explicit_nulls(data, _BULK_NOT_NULL_UPDATE_FIELDS)

    @model_validator(mode="after")
    def validate_has_update(self) -> EventBulkUpdate:
        # Check ``model_fields_set`` rather than non-None values so explicit
        # nulls (such as ``{"owner_id": null}``) count as a valid clear update.
        if not (self.model_fields_set - {"event_ids"}):
            raise ValueError(
                "At least one of status, sunset_at, owner_id or reviewed must be provided"
            )
        return self


class EventMove(BaseModel):
    direction: Literal["up", "down"]
    visible_event_ids: list[uuid.UUID] | None = None


# Ids must be unique; duplicates are rejected with 400. Kept as a comment
# rather than a docstring so OpenAPI schema descriptions stay unchanged.
class EventReorder(BaseModel):
    event_ids: list[uuid.UUID] = Field(min_length=1)


class EventFieldVariableValueResponse(BaseModel):
    """The values a scan sampled from the column behind a property on an event field."""

    id: uuid.UUID
    variable_id: uuid.UUID
    variable_name: str
    source_column: str
    value_kind: VariableValueKind
    observed_count: int = Field(
        description=(
            "Distinct values counted in source_column. May include values from other events."
        ),
    )
    values: list[str] = Field(
        default=[],
        description=(
            "Values sampled from source_column. May include values this event never sent."
        ),
    )
    # Last write time, not last confirmation; see
    # ``VariableValueContextResponse.updated_at`` in ``schemas/variable.py``.
    updated_at: datetime
    # True when the variable is excluded from scans, meaning ``values`` holds
    # the last observed values rather than a live reading.
    excluded_from_scans: bool = False

    model_config = {"from_attributes": True}


class ObservedFieldValue(BaseModel):
    value: str
    # Summed breakdown-row count; None when the adapter returned no counts.
    count: int | None = None
    # ``count / total_count`` over the FULL set, values past the cap included.
    share: float | None = None


class EventFieldObservedValues(BaseModel):
    """The values the last observing scan saw for this field, when it saw several.

    Read from the main-branch row; a branch copy shows its main twin's. Null
    when the field had one value, was never observed varying, or the response
    is a list (only the single-event reads attach it).
    """

    distinct_count: int
    total_count: int | None = None
    # Busiest first, at most 20.
    values: list[ObservedFieldValue] = []
    # Rows carried by values past the 20 kept; None when counts are unknown.
    other_count: int | None = None
    observed_at: datetime
    scan_config_id: uuid.UUID | None = None


class EventFieldValueResponse(BaseModel):
    id: uuid.UUID
    field_definition_id: uuid.UUID
    value: str
    # True when a user authored this value; ``_upsert_field_values`` never
    # overwrites authored values during scans.
    is_authored: bool = False
    variable_values: list[EventFieldVariableValueResponse] = []
    observed_values: EventFieldObservedValues | None = None

    model_config = {"from_attributes": True}


class EventMetaValueResponse(BaseModel):
    id: uuid.UUID
    meta_field_definition_id: uuid.UUID
    value: str

    model_config = {"from_attributes": True}


class EventTagResponse(BaseModel):
    id: uuid.UUID
    name: str

    model_config = {"from_attributes": True}


class EventChangeResponse(BaseModel):
    id: uuid.UUID
    event_id: uuid.UUID
    user_id: uuid.UUID | None = None
    user_email: str | None = None
    # ``"tripl (scan)"`` on a change the metrics worker made (auto-live). ``None``
    # on a user's edit, also when that user was deleted and ``user_id`` is null.
    author_label: str | None = None
    field: str
    old_value: str | None = None
    new_value: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class EventResponse(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    event_type_id: uuid.UUID
    event_type: EventTypeBrief
    name: str
    # Identity key matched by scans (``core/analyzers/event_generator.py``).
    # Renaming ``name`` leaves ``source_name`` unchanged so scans do not create
    # duplicates. ``None`` until a scan or naming rule sets it.
    source_name: str | None = None
    # Human label shown beside ``name``; empty when unset.
    title: str = ""
    description: str
    required_presence_threshold: float | None = None
    order: int
    status: EventStatus
    sunset_at: datetime | None = None
    # Replacement event for a retired event. Omitted from list responses.
    superseded_by_event_id: uuid.UUID | None = None
    last_seen_at: datetime | None = None
    # Earliest metric bucket with traffic (from the main twin on a branch).
    # ``None`` until a collection finds traffic.
    first_seen_at: datetime | None = None
    # Main-branch counterpart id for a branch copy, populated on single-event
    # reads only. ``None`` on main or when no main twin exists.
    main_event_id: uuid.UUID | None = None
    # Open sunset and silent-successor lifecycle findings (from the main twin
    # on a branch). Populated on single-event reads only.
    lifecycle_findings: list[LifecycleFindingResponse] = []
    owner_id: uuid.UUID | None = None
    reviewed: bool = False
    metric_breakdown_columns: list[str] = []
    drift_count: int = 0
    tags: list[EventTagResponse] = []
    field_values: list[EventFieldValueResponse] = []
    meta_values: list[EventMetaValueResponse] = []
    created_at: datetime
    updated_at: datetime
    # Plan branch owning this row. A main event carries main's branch id, not
    # null. A single-event read may answer for a branch the request did not
    # name, and the client uses this id to switch to it.
    branch_id: uuid.UUID | None = None

    model_config = {"from_attributes": True}


class EventMutationResponse(EventResponse):
    """Event returned after a create or update, with advisory template warnings."""

    warnings: list[str] = Field(default_factory=list)


class EventListItemResponse(BaseModel):
    """Slim variant of ``EventResponse`` for list endpoints, omitting ``event_type``."""

    id: uuid.UUID
    project_id: uuid.UUID
    event_type_id: uuid.UUID
    name: str
    # Scan identity key. Clients checking identity collisions must test
    # ``source_name`` and fall back to ``name`` only when ``source_name`` is null.
    source_name: str | None = None
    title: str = ""
    description: str
    required_presence_threshold: float | None = None
    order: int
    status: EventStatus
    sunset_at: datetime | None = None
    last_seen_at: datetime | None = None
    # Earliest metric bucket with traffic, as stored on this row. ``None`` on
    # branch copies: only the single-event read takes it from the main twin.
    first_seen_at: datetime | None = None
    owner_id: uuid.UUID | None = None
    reviewed: bool = False
    metric_breakdown_columns: list[str] = []
    drift_count: int = 0
    # Unanswered discussion threads (from the main twin on a branch; lapsed
    # snoozes count again). Populated by ``list_events`` only.
    open_question_count: int = 0
    # True when at least one enabled alert rule watches this event.
    monitored: bool = False
    # True when an open sunset or silent-successor lifecycle finding exists.
    lifecycle_warning: bool = False
    tags: list[EventTagResponse] = []
    field_values: list[EventFieldValueResponse] = []
    meta_values: list[EventMetaValueResponse] = []
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class EventListResponse(BaseModel):
    items: list[EventListItemResponse]
    total: int


# Names one identity lookup takes. The bulk form checks up to 100 pasted names;
# the bound keeps a query string (and one SELECT's IN list) finite.
MAX_IDENTITY_LOOKUP_NAMES = 200


class EventIdentityHolder(BaseModel):
    """An event that already answers to a looked-up identity.

    ``identity`` is the name that was asked about; ``name`` is the holder's own
    name, which differs when a scanned event has since been renamed.
    """

    identity: str
    event_id: uuid.UUID
    name: str
    source_name: str | None


class EventIdentityHoldersResponse(BaseModel):
    items: list[EventIdentityHolder]


class EventWarehouseSqlResponse(BaseModel):
    """Warehouse SQL derived on request to select this event's rows. It is not run.

    ``sql`` is null, with ``reason`` set, when no query can be built, for example
    when no scan reads this event type. ``exact`` is false when part of the
    event's identity could not be written as a filter. That part is left out and
    named in ``notes``, so the filters match more rows, never fewer.
    """

    sql: str | None
    dialect: str | None
    scan_config_id: uuid.UUID | None
    scan_config_name: str | None
    exact: bool
    notes: list[str]
    reason: str | None
