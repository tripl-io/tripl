import uuid

from fastapi import APIRouter

from tripl.api.audit import AuditDep
from tripl.api.deps import BranchIdDep, EditorUserDep, SessionDep, hold_main_for_a_write
from tripl.models.event_type import EventType
from tripl.schemas.event_type import EventTypeCreate, EventTypeResponse, EventTypeUpdate
from tripl.schemas.schema_drift import (
    SchemaDriftActionRequest,
    SchemaDriftListResponse,
    SchemaDriftResponse,
)
from tripl.services.events import event_type_service, schema_drift_service

router = APIRouter(prefix="/projects/{slug}/event-types", tags=["event-types"])


@router.get("", response_model=list[EventTypeResponse])
async def list_event_types(
    session: SessionDep, slug: str, branch_id: BranchIdDep
) -> list[EventTypeResponse]:
    return await event_type_service.list_event_types(session, slug, branch_id)


@router.post("", response_model=EventTypeResponse, status_code=201)
async def create_event_type(
    session: SessionDep,
    slug: str,
    data: EventTypeCreate,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> EventType:
    et = await event_type_service.create_event_type(session, slug, data, branch_id)
    await audit("event_type.create", et, payload=data)
    return et


@router.get("/{event_type_id}", response_model=EventTypeResponse)
async def get_event_type(
    session: SessionDep,
    slug: str,
    event_type_id: uuid.UUID,
    branch_id: BranchIdDep,
) -> EventType:
    return await event_type_service.read_event_type(session, slug, event_type_id, branch_id)


@router.patch("/{event_type_id}", response_model=EventTypeResponse)
async def update_event_type(
    session: SessionDep,
    slug: str,
    event_type_id: uuid.UUID,
    data: EventTypeUpdate,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> EventType:
    et = await event_type_service.update_event_type(session, slug, event_type_id, data, branch_id)
    await audit("event_type.update", et, payload=data.model_dump(exclude_unset=True))
    return et


@router.delete("/{event_type_id}", status_code=204)
async def delete_event_type(
    session: SessionDep,
    slug: str,
    event_type_id: uuid.UUID,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> None:
    name = await event_type_service.delete_event_type(session, slug, event_type_id, branch_id)
    await audit("event_type.delete", target_id=event_type_id, target_name=name)


@router.get("/{event_type_id}/drifts", response_model=SchemaDriftListResponse)
async def list_event_type_drifts(
    session: SessionDep, slug: str, event_type_id: uuid.UUID
) -> SchemaDriftListResponse:
    return await schema_drift_service.list_drifts_for_event_type(session, slug, event_type_id)


@router.post("/drifts/{drift_id}/actions", response_model=SchemaDriftResponse)
async def apply_schema_drift_action(
    session: SessionDep,
    slug: str,
    drift_id: uuid.UUID,
    data: SchemaDriftActionRequest,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> SchemaDriftResponse:
    if data.action == "accept":
        await hold_main_for_a_write(session, slug, current_user)
    drift = await schema_drift_service.apply_drift_action(
        session,
        slug,
        drift_id,
        data,
        current_user,
    )
    await audit(
        f"schema_drift.{data.action}",
        target_id=drift_id,
        target_name=drift.field_name,
        payload=data,
    )
    return drift
