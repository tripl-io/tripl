"""Responses for ``GET /projects/{slug}/plan/export``.

Two formats of a plan branch: ``jsonschema`` (JSON Schema draft 2020-12 per
non-archived event) and ``codegen_model`` (event types, fields, events, and
variables for ``tripl codegen``).

Both include the revision, branch, and a deterministic ``plan_hash`` with no
timestamp so identical plans export byte-identically. Passing
``?merge_with_main=true`` populates ``merged_with_main`` via
``plan_branch_merged_plan_service``; otherwise the key is omitted.
"""

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

from tripl.schemas.plan_validation import PlanMergedWithMain

PlanExportFormat = Literal["jsonschema", "codegen_model"]


class PlanExportMeta(BaseModel):
    # The latest plan revision of the project (main), or the base revision a
    # branch was opened from; for a branch merged with main, main's latest
    # revision, the plan the merge stands on. ``None`` when no revision was
    # ever taken.
    revision: uuid.UUID | None = None
    # The branch's name ("main" for main) and id.
    branch: str
    branch_id: uuid.UUID
    # sha256 over the exported content; changes whenever the export would.
    plan_hash: str
    # What ``?merge_with_main=true`` did. Omitted when the parameter was not sent.
    # When it was sent, a missing key tells the caller that the server does not
    # support it. Not part of ``plan_hash``: equal content hashes alike however it
    # was read.
    merged_with_main: PlanMergedWithMain | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class PlanExportJsonSchemaBundle(PlanExportMeta):
    format: Literal["jsonschema"] = "jsonschema"
    # Maps ``<event_type>/<identity>`` to a JSON Schema draft 2020-12 document.
    schemas: dict[str, dict[str, Any]] = Field(default_factory=dict)


class CodegenField(BaseModel):
    name: str
    display_name: str = ""
    description: str = ""
    required: bool = False
    # The plan's field type: string | number | boolean | json | enum | url.
    type: str
    # Every value the plan allows for this field on this type, as the exact
    # plan strings, in plan order; ``None`` when the value is free.
    values: list[str] | None = None
    # The variable backing the field when every event of the type fills it
    # with the same ``${variable}`` token; its name.
    variable: str | None = None


class CodegenProperty(BaseModel):
    """One typed property of an event: a leaf of one of its JSON fields."""

    # The JSON field and the dotted path inside it (``properties`` / ``cart.total``).
    field: str
    path: str
    # The variable the leaf names; ``None`` for a literal the event always sends.
    variable: str | None = None
    # The variable's ``variable_type``; ``None`` for a literal.
    type: str | None = None
    # The property as JSON Schema: type, format, items, and ``enum`` from the
    # allowed values; ``{"const": ...}`` for a literal.
    json_schema: dict[str, Any] = Field(default_factory=dict)
    required: bool = False
    # The allowed values for this event (its override, else the global list),
    # as plan strings; ``None`` when free.
    values: list[str] | None = None
    literal: Any = None


class CodegenEvent(BaseModel):
    identity: str
    name: str
    description: str = ""
    status: str
    # Maps field name to stored plan value (a literal or ``${token}`` template).
    field_values: dict[str, str] = Field(default_factory=dict)
    # Maps each ``${token}`` spelling of an overridden variable to this event's
    # allowed-value list (replacing the variable's global list). Tokens are
    # sorted and values stay in plan order.
    overrides: dict[str, list[str]] = Field(default_factory=dict)
    deprecated: bool = False
    # Typed JSON properties ordered by field then path.
    properties: list[CodegenProperty] = Field(default_factory=list)


class CodegenEventType(BaseModel):
    name: str
    display_name: str = ""
    description: str = ""
    # The governing ``event_name_format`` (``{category}:{action}:{label}``), if any.
    name_rule: str | None = None
    fields: list[CodegenField] = Field(default_factory=list)
    events: list[CodegenEvent] = Field(default_factory=list)


class CodegenVariable(BaseModel):
    name: str
    allowed_values: list[str] = Field(default_factory=list)
    # Every ``${token}`` spelling that resolves to this variable (name, source
    # name, bindings), so a stored template can be mapped back to it.
    tokens: list[str] = Field(default_factory=list)
    variable_type: str = "string"
    json_schema: dict[str, Any] | None = None


class PlanExportCodegenModel(PlanExportMeta):
    format: Literal["codegen_model"] = "codegen_model"
    event_types: list[CodegenEventType] = Field(default_factory=list)
    variables: list[CodegenVariable] = Field(default_factory=list)
