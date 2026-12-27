"""Request and response schemas for ``POST /projects/{slug}/plan/validate``.

Validates a batch of tracking calls against a plan without persisting anything,
returning one verdict per call in order plus summary totals. A field value of
``null`` means the value is only known at runtime and is never an error.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints

#: The most calls one request may carry. The CLI batches above this.
MAX_VALIDATION_ITEMS = 5000
MAX_FIELDS_PER_ITEM = 200

FieldKey = Annotated[str, StringConstraints(min_length=1, max_length=255)]
FieldValue = Annotated[str, StringConstraints(max_length=2000)]

PlanValidationCode = Literal[
    "unknown_event_type",
    "unknown_event",
    "deprecated_event",
    "unknown_field",
    "missing_required_field",
    "value_not_allowed",
    "dynamic_value",
    "too_dynamic",
    "wrong_type",
    "policy_violation",
    "unevaluable_contract",
]


class PlanValidationItemIn(BaseModel):
    # Echoed back as-is; the CLI sends "path:line" or the payload line number.
    # Defaults to the item's position in the batch.
    ref: str | None = Field(None, max_length=1000)
    event_type: str | None = Field(None, max_length=100)
    # The event's identity or name, as the call spells it. ``${...}`` holes
    # stand for interpolated parts (``promo_sheet_${id}_shown``).
    name: str | None = Field(None, max_length=500)
    # Scalars only; numbers and booleans are rendered the way the scan renders
    # a JSON value (``core.plan_validation.scalar_text``).
    fields: dict[FieldKey, FieldValue | bool | int | float | None] = Field(
        default_factory=dict, max_length=MAX_FIELDS_PER_ITEM
    )
    # A free-form property dict. Its keys are checked as field names and its
    # scalar values as field values; containers are accepted unchecked.
    properties: dict[FieldKey, Any] | None = Field(None, max_length=MAX_FIELDS_PER_ITEM)
    # Payload mode: the item is the whole event, so a required field it lacks
    # is an error. A static scan cannot know that and leaves this false.
    complete: bool = False


class PlanValidationRequest(BaseModel):
    items: list[PlanValidationItemIn] = Field(..., max_length=MAX_VALIDATION_ITEMS)
    # Report values set at runtime as ``info`` findings (``tripl check --strict``).
    strict: bool = False


class PlanValidationFinding(BaseModel):
    code: PlanValidationCode
    severity: Literal["error", "warning", "info"]
    field: str | None = None
    message: str
    # Set on a ``policy_violation`` finding: the installed extension's rule the
    # call breaks (``naming.event``, say). Community reports no such findings.
    rule: str | None = None


class PlanValidationItemResult(BaseModel):
    ref: str
    status: Literal["ok", "warning", "error"]
    event_id: uuid.UUID | None = None
    # The identity the call was matched by, with ``${key}`` holes for the
    # parts only known at runtime.
    identity: str | None = None
    findings: list[PlanValidationFinding] = Field(default_factory=list)


class PlanValidationSummary(BaseModel):
    ok: int = 0
    warnings: int = 0
    errors: int = 0


PlanMergeUnavailable = Literal[
    "main", "branch_ended", "no_base", "incomplete_base", "update_blocked"
]


class PlanMergeConflict(BaseModel):
    """A field changed on both the branch and main since the branch opened.

    ``taken`` indicates which side the merged preview used: ``branch`` by
    default, ``main`` when a stored choice picked main or merge preserves
    main's event status, or ``both`` on an identity clash.
    """

    entity_type: Literal[
        "event_type", "field_definition", "event", "variable", "meta_field", "relation"
    ]
    # The dotted natural key the conflicts list and a stored choice use.
    name: str
    label: str
    # The event type of a field definition or an event.
    parent: str | None = None
    # The field, or ``@presence``: deleted on one side and changed on the
    # other. For an ``identity_clash``, the attribute two rows share
    # (``name`` / ``source_name``).
    field: str
    kind: Literal["changed_on_both", "added_on_both", "presence", "identity_clash"]
    # ``main``: a choice stored on the branch picked main's, or an event's
    # status the merge keeps as main's. ``both``: an identity clash keeps both
    # rows; "Update from main" refuses it until the branch's row is renamed.
    taken: Literal["branch", "main", "both"]
    stored_choice: bool = False
    # Whether the field can change a check's verdict at all (a description or
    # a colour cannot).
    affects_check: bool = True


class PlanMergedWithMain(BaseModel):
    """Status of ``?merge_with_main=true`` validation or export.

    When ``used`` is false, the plan was read as it stands and ``unavailable`` says
    why: ``main`` (it is main), ``branch_ended`` (merged or closed), ``no_base`` or
    ``incomplete_base`` (no usable base to compare with main), ``update_blocked``
    (main changed or refers to a row whose name several branch rows share).
    ``behind_main``: main changed since the branch's base; ``None`` if unknown.
    """

    used: bool
    unavailable: PlanMergeUnavailable | None = None
    message: str | None = None
    behind_main: bool | None = None
    # Hash of main's plan read for the merge; differing hashes across batches
    # mean main changed mid-run.
    main_hash: str | None = None
    conflicts: list[PlanMergeConflict] = Field(default_factory=list)


class PlanValidationPlan(BaseModel):
    """Plan metadata identifying which plan produced the validation results.

    ``revision``, ``plan_hash``, and ``created_at`` are ``None`` for a live
    plan and populated when validating against a stored ``?revision=``.
    ``merged_with_main`` is populated only when ``?merge_with_main=true``.
    """

    revision: uuid.UUID | None = None
    plan_hash: str | None = None
    created_at: datetime | None = None
    merged_with_main: PlanMergedWithMain | None = None


class PlanValidationResponse(BaseModel):
    items: list[PlanValidationItemResult]
    summary: PlanValidationSummary
    plan: PlanValidationPlan = Field(default_factory=PlanValidationPlan)
