import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Query

from tripl.api.audit import AuditDep
from tripl.api.deps import BranchIdDep, EditorUserDep, SessionDep, hold_main_for_a_write
from tripl.models.property_drift import PropertyDriftKind
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.models.variable_value import VariableValue
from tripl.schemas.pagination import Offset
from tripl.schemas.property_drift import (
    PropertyDriftActionRequest,
    PropertyDriftListResponse,
    PropertyDriftResponse,
)
from tripl.schemas.property_events import (
    PropertyEventResponse,
    PropertyEventsBulkDelete,
    PropertyEventsBulkResult,
    PropertyEventsBulkUpsert,
)
from tripl.schemas.variable import (
    VariableBulkDelete,
    VariableBulkUpdate,
    VariableCreate,
    VariableEventOverrideResponse,
    VariableEventOverrideUpsert,
    VariableListResponse,
    VariableResponse,
    VariableUpdate,
    VariableValueContextResponse,
)
from tripl.schemas.variable_value_drift import (
    VariableValueDriftActionRequest,
    VariableValueDriftListResponse,
    VariableValueDriftResponse,
)
from tripl.services.audit import audit_service
from tripl.services.events import (
    property_drift_service,
    property_events_service,
    variable_service,
    variable_value_drift_service,
    variable_value_service,
)

router = APIRouter(prefix="/projects/{slug}/properties", tags=["properties"])

DEFAULT_PAGE_SIZE = 200
MAX_PAGE_SIZE = 5000


@router.post("/bulk-update", status_code=204)
async def bulk_update_properties(
    session: SessionDep,
    slug: str,
    data: VariableBulkUpdate,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> None:
    await variable_service.bulk_update_variables(session, slug, data, branch_id)
    await audit("variable.bulk_update", payload=data.model_dump(mode="json", exclude_none=True))


@router.post("/bulk-delete", status_code=204)
async def bulk_delete_properties(
    session: SessionDep,
    slug: str,
    data: VariableBulkDelete,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> None:
    deleted = await variable_service.bulk_delete_variables(session, slug, data, branch_id)
    await audit(
        "variable.bulk_delete",
        payload=audit_service.bulk_payload(
            "variable",
            [variable_id for variable_id, _ in deleted],
            names=[name for _, name in deleted],
        ),
    )


# Registered before the /{variable_id} routes, like "drifts" below.
@router.get("/property-drifts", response_model=PropertyDriftListResponse)
async def list_property_drifts(
    session: SessionDep,
    slug: str,
    variable_id: uuid.UUID | None = None,
    event_id: uuid.UUID | None = None,
    kind: PropertyDriftKind | None = None,
    active_only: bool = False,
) -> PropertyDriftListResponse:
    """List new, missing-required, and type-changed property drifts detected by scans."""
    return await property_drift_service.list_property_drifts(
        session,
        slug,
        variable_id=variable_id,
        event_id=event_id,
        kind=kind,
        active_only=active_only,
    )


# No ``BranchIdDep``, for the reason ``apply_value_drift_action`` gives: the
# drift is detected on main and accepting it writes to main.
@router.post("/property-drifts/{drift_id}/action", response_model=PropertyDriftResponse)
async def apply_property_drift_action(
    session: SessionDep,
    slug: str,
    drift_id: uuid.UUID,
    data: PropertyDriftActionRequest,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> PropertyDriftResponse:
    if data.action == "accept":
        await hold_main_for_a_write(session, slug, current_user)
    result = await property_drift_service.apply_property_drift_action(
        session, slug, drift_id, data, current_user
    )
    await audit(
        "variable.property_drift_action",
        target_id=result.variable_id,
        target_name=result.variable_name,
        payload={
            **data.model_dump(mode="json", exclude_none=True),
            "kind": result.kind.value,
            **({"event_name": result.event_name} if result.event_name else {}),
        },
    )
    return result


# Registered before the /{variable_id} routes so the literal "drifts" segment
# never gets parsed as a variable id.
@router.get("/drifts", response_model=VariableValueDriftListResponse)
async def list_value_drifts(
    session: SessionDep,
    slug: str,
    variable_id: uuid.UUID | None = None,
    event_id: uuid.UUID | None = None,
) -> VariableValueDriftListResponse:
    return await variable_value_drift_service.list_value_drifts(
        session, slug, variable_id, event_id
    )


# Intentionally omits ``BranchIdDep``: value drifts are detected and applied
# only on main, so binding ``?branch=`` would misattribute the audit row to a
# branch that was never modified. Without ``BranchIdDep`` nothing else locks
# main or asks its write policies, so ``accept`` must call ``hold_main_for_a_write``.
@router.post("/drifts/{drift_id}/action", response_model=VariableValueDriftResponse)
async def apply_value_drift_action(
    session: SessionDep,
    slug: str,
    drift_id: uuid.UUID,
    data: VariableValueDriftActionRequest,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> VariableValueDriftResponse:
    if data.action == "accept":
        await hold_main_for_a_write(session, slug, current_user)
    result = await variable_value_drift_service.apply_drift_action(
        session, slug, drift_id, data, current_user
    )
    await audit(
        "variable.drift_action",
        target_id=result.variable_id,
        target_name=result.variable_name,
        payload=data.model_dump(mode="json", exclude_none=True),
    )
    return result


@router.get("", response_model=VariableListResponse)
async def list_properties(
    session: SessionDep,
    slug: str,
    branch_id: BranchIdDep,
    offset: Offset = 0,
    # Ceiling sized above the largest known project's variable count so a
    # single-page fetch stays possible; the default keeps unaware clients off
    # the multi-hundred-KB payload.
    limit: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    usage: Literal["all", "used", "unused"] = Query(
        "all",
        description=(
            "Narrow to the variables nothing refers to ('unused' — exactly the "
            "set the retirement sweep would take) or to their complement "
            "('used'). Declared as an enum rather than a free string so an "
            "unknown value is a 422 and not a 500."
        ),
    ),
) -> VariableListResponse:
    items, total = await variable_service.list_variables(
        session, slug, branch_id, offset=offset, limit=limit, usage=usage
    )
    return VariableListResponse(
        items=[VariableResponse.model_validate(item) for item in items],
        total=total,
    )


@router.post("", response_model=VariableResponse, status_code=201)
async def create_property(
    session: SessionDep,
    slug: str,
    data: VariableCreate,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> Variable:
    v = await variable_service.create_variable(session, slug, data, branch_id)
    await audit("variable.create", v, payload=data)
    return v


@router.get("/{variable_id}/values", response_model=list[VariableValueContextResponse])
async def list_property_values(
    session: SessionDep,
    slug: str,
    variable_id: uuid.UUID,
    branch_id: BranchIdDep,
) -> list[VariableValue]:
    """List the event fields that use a property, with the values sampled for each.

    Values and counts come from the source column and may include values the
    event never sent.
    """
    return await variable_value_service.list_variable_values(session, slug, variable_id, branch_id)


@router.delete("/{variable_id}/values", status_code=204)
async def clear_property_values(
    session: SessionDep,
    slug: str,
    variable_id: uuid.UUID,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
    context_id: Annotated[
        uuid.UUID | None,
        Query(
            description=(
                "Clear one context row instead of all of them. The id is the `id` on"
                " VariableValueContextResponse — the same value /values already returns,"
                " so a client can scope the clear to a single (event, field)."
            ),
        ),
    ] = None,
) -> None:
    """Clear observed value contexts for a property while keeping its definition.

    Requires editor access. Pass ``context_id`` to remove a single observed
    context instead of all of them.
    """
    name, removed = await variable_service.clear_variable_values(
        session, slug, variable_id, branch_id, context_id
    )
    await audit(
        "variable.values_clear",
        target_id=variable_id,
        target_name=name,
        payload={
            "removed": removed,
            **({"context_id": str(context_id)} if context_id else {}),
        },
    )


@router.get("/{variable_id}/event-overrides", response_model=list[VariableEventOverrideResponse])
async def list_event_overrides(
    session: SessionDep,
    slug: str,
    variable_id: uuid.UUID,
    branch_id: BranchIdDep,
) -> list[VariableEventValueOverride]:
    return await variable_service.list_event_overrides(session, slug, variable_id, branch_id)


@router.get("/{variable_id}/events", response_model=list[PropertyEventResponse])
async def list_property_events(
    session: SessionDep,
    slug: str,
    variable_id: uuid.UUID,
    branch_id: BranchIdDep,
) -> list[PropertyEventResponse]:
    """List events carrying this property, with required flag, override, and presence."""
    return await property_events_service.list_property_events(session, slug, variable_id, branch_id)


# Registered before "/{variable_id}/event-overrides/{event_id}" so "bulk" is
# not read as an event id.
@router.post("/{variable_id}/event-overrides/bulk", response_model=PropertyEventsBulkResult)
async def bulk_upsert_event_overrides(
    session: SessionDep,
    slug: str,
    variable_id: uuid.UUID,
    data: PropertyEventsBulkUpsert,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> PropertyEventsBulkResult:
    """Attach or update this property across multiple events atomically (editor required)."""
    variable_name, touched, result = await property_events_service.bulk_upsert_property_events(
        session, slug, variable_id, data, branch_id
    )
    await audit(
        "variable.override_bulk_set",
        target_id=variable_id,
        target_name=variable_name,
        payload=audit_service.bulk_payload(
            "event",
            [event_id for event_id, _ in touched],
            names=[name for _, name in touched],
            extra={
                **data.model_dump(mode="json", exclude_unset=True, exclude={"event_ids"}),
                "created": result.created,
            },
        ),
    )
    return result


@router.post("/{variable_id}/event-overrides/bulk-delete", response_model=PropertyEventsBulkResult)
async def bulk_delete_event_overrides(
    session: SessionDep,
    slug: str,
    variable_id: uuid.UUID,
    data: PropertyEventsBulkDelete,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> PropertyEventsBulkResult:
    """Remove this property from multiple events (editor required).

    Events that do not carry the property are skipped.
    """
    variable_name, removed, result = await property_events_service.bulk_delete_property_events(
        session, slug, variable_id, data, branch_id
    )
    await audit(
        "variable.override_bulk_delete",
        target_id=variable_id,
        target_name=variable_name,
        payload=audit_service.bulk_payload(
            "event",
            [event_id for event_id, _ in removed],
            names=[name for _, name in removed],
        ),
    )
    return result


@router.put(
    "/{variable_id}/event-overrides/{event_id}",
    response_model=VariableEventOverrideResponse,
)
async def upsert_event_override(
    session: SessionDep,
    slug: str,
    variable_id: uuid.UUID,
    event_id: uuid.UUID,
    data: VariableEventOverrideUpsert,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> VariableEventValueOverride:
    override, variable_name = await variable_service.upsert_event_override(
        session, slug, variable_id, event_id, data, branch_id
    )
    await audit(
        "variable.override_set",
        target_id=variable_id,
        # Use the variable's name as target_name; event details live in payload.
        target_name=variable_name,
        payload={
            "event_id": str(event_id),
            "event_name": override.event_name,
            **data.model_dump(exclude_unset=True),
        },
    )
    return override


@router.delete("/{variable_id}/event-overrides/{event_id}", status_code=204)
async def delete_event_override(
    session: SessionDep,
    slug: str,
    variable_id: uuid.UUID,
    event_id: uuid.UUID,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> None:
    variable_name, event_name = await variable_service.delete_event_override(
        session, slug, variable_id, event_id, branch_id
    )
    await audit(
        "variable.override_delete",
        target_id=variable_id,
        target_name=variable_name,
        payload={"event_id": str(event_id), "event_name": event_name},
    )


@router.patch("/{variable_id}", response_model=VariableResponse)
async def update_property(
    session: SessionDep,
    slug: str,
    variable_id: uuid.UUID,
    data: VariableUpdate,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> Variable:
    v, previous_name = await variable_service.update_variable(
        session, slug, variable_id, data, branch_id
    )
    # Include ``previous_name`` on renames because ``update_variable`` rewrites
    # ``${old}`` to ``${new}`` across event field values on the branch, and the
    # replaced token would otherwise be lost from the audit trail. Any future
    # side effect in ``update_variable`` needs its own payload key or action.
    payload = data.model_dump(exclude_unset=True)
    if previous_name != v.name:
        payload["previous_name"] = previous_name
    await audit("variable.update", v, payload=payload)
    return v


@router.delete("/{variable_id}", status_code=204)
async def delete_property(
    session: SessionDep,
    slug: str,
    variable_id: uuid.UUID,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> None:
    # The service does the branch-scoped indexed lookup, raises the 404 when the
    # variable is missing, and hands back the name for the audit record.
    name = await variable_service.delete_variable(session, slug, variable_id, branch_id)
    await audit("variable.delete", target_id=variable_id, target_name=name)
