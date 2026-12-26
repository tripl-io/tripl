import uuid

from fastapi import APIRouter, Depends

from tripl.api.audit import AuditDep
from tripl.api.deps import BranchIdDep, EditorUserDep, SessionDep, get_editor_user
from tripl.models.field_definition import FieldDefinition
from tripl.schemas.field_definition import (
    FieldDefinitionBulkCreate,
    FieldDefinitionCreate,
    FieldDefinitionResponse,
    FieldDefinitionUpdate,
    FieldReorder,
)
from tripl.services.events import field_service

router = APIRouter(prefix="/projects/{slug}/event-types/{event_type_id}/fields", tags=["fields"])
_editor_required = [Depends(get_editor_user)]


@router.get("", response_model=list[FieldDefinitionResponse])
async def list_fields(
    session: SessionDep,
    slug: str,
    event_type_id: uuid.UUID,
    branch_id: BranchIdDep,
) -> list[FieldDefinition]:
    return await field_service.list_fields(session, slug, event_type_id, branch_id)


@router.post("", response_model=FieldDefinitionResponse, status_code=201)
async def create_field(
    session: SessionDep,
    slug: str,
    event_type_id: uuid.UUID,
    data: FieldDefinitionCreate,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> FieldDefinition:
    field = await field_service.create_field(session, slug, event_type_id, data, branch_id)
    await audit("field.create", field, target_type="field_definition", payload=data)
    return field


@router.post("/bulk", response_model=list[FieldDefinitionResponse], status_code=201)
async def bulk_create_fields(
    session: SessionDep,
    slug: str,
    event_type_id: uuid.UUID,
    data: FieldDefinitionBulkCreate,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> list[FieldDefinition]:
    before = await field_service.list_fields(session, slug, event_type_id, branch_id)
    before_names = {f.name for f in before}
    fields = await field_service.bulk_create_fields(session, slug, event_type_id, data, branch_id)
    created = [f for f in fields if f.name not in before_names]
    for field in created:
        await audit("field.create", field, target_type="field_definition")
    return fields


@router.patch(
    "/reorder",
    response_model=list[FieldDefinitionResponse],
    dependencies=_editor_required,
)
async def reorder_fields(
    session: SessionDep,
    slug: str,
    event_type_id: uuid.UUID,
    data: FieldReorder,
    branch_id: BranchIdDep,
) -> list[FieldDefinition]:
    return await field_service.reorder_fields(session, slug, event_type_id, data, branch_id)


@router.patch("/{field_id}", response_model=FieldDefinitionResponse)
async def update_field(
    session: SessionDep,
    slug: str,
    event_type_id: uuid.UUID,
    field_id: uuid.UUID,
    data: FieldDefinitionUpdate,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> FieldDefinition:
    field = await field_service.update_field(
        session, slug, event_type_id, field_id, data, branch_id
    )
    await audit(
        "field.update",
        field,
        target_type="field_definition",
        payload=data.model_dump(exclude_unset=True),
    )
    return field


@router.delete("/{field_id}", status_code=204)
async def delete_field(
    session: SessionDep,
    slug: str,
    event_type_id: uuid.UUID,
    field_id: uuid.UUID,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> None:
    name = await field_service.delete_field(session, slug, event_type_id, field_id, branch_id)
    await audit(
        "field.delete", target_type="field_definition", target_id=field_id, target_name=name
    )
