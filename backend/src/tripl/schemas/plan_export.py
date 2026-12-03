"""Responses of ``GET /projects/{slug}/plan/export`` (GH #262, F09).

Two shapes of the same branch of the plan:

* ``jsonschema`` - one JSON Schema (draft 2020-12) per non-archived event,
  keyed ``<event_type>/<identity>``: the event's fields as properties, the
  required ones listed, enums from variables' allowed values and field enum
  options, ``pattern`` / ``minimum`` / ``maximum`` from the field contracts.
* ``codegen_model`` - the plan shaped for ``tripl codegen``: event types with
  their naming rule and fields (each with the closed list of values the plan
  allows, or ``null`` when free), their events, and the variables.

Both carry the plan revision and branch they were read from, and a
``plan_hash`` over the content, so generated code can name what it was built
from and a CI drift check can compare cheaply. Neither carries a timestamp:
the same plan exports byte-identical.

``?merge_with_main=true`` with a branch exports the branch merged into main as
main is now (``plan_branch_merged_plan_service``); ``merged_with_main`` then
says whether it was, why not, and which fields both sides changed, exactly as
``POST /plan/validate`` does. Without the parameter the key is left out.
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
    # What ``?merge_with_main=true`` did; left out of the answer when it was not
    # asked, so an export without it is byte-identical to one from before the
    # parameter existed, and a caller tells "not merged, and why" from an older
    # server that ignored it. Not part of ``plan_hash``: the same content hashes
    # alike however it was read.
    merged_with_main: PlanMergedWithMain | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class PlanExportJsonSchemaBundle(PlanExportMeta):
    format: Literal["jsonschema"] = "jsonschema"
    # ``<event_type>/<identity>`` -> a JSON Schema draft 2020-12 document.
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
    """One typed property of an event: a leaf of one of its JSON fields (F23)."""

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
    # Field name -> the stored plan value (a literal or a ``${token}`` template).
    field_values: dict[str, str] = Field(default_factory=dict)
    # ``${token}`` -> this event's override list for the variable, which
    # REPLACES the variable's global ``allowed_values`` for this event only.
    # Keyed by every token spelling of the variable; tokens sorted, values in
    # plan order. Empty when the event overrides nothing.
    overrides: dict[str, list[str]] = Field(default_factory=dict)
    deprecated: bool = False
    # The event's typed JSON properties (F23), by field then path.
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
