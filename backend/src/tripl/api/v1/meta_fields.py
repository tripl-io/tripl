import uuid

from fastapi import APIRouter

from tripl.api.audit import AuditDep
from tripl.api.deps import BranchIdDep, EditorUserDep, SessionDep
from tripl.models.meta_field_definition import MetaFieldDefinition
from tripl.schemas.meta_field import (
    MetaFieldCreate,
    MetaFieldResponse,
    MetaFieldUpdate,
    MetaFieldUsageResponse,
)
from tripl.services.events import meta_field_service

router = APIRouter(prefix="/projects/{slug}/meta-fields", tags=["meta-fields"])


@router.get("", response_model=list[MetaFieldResponse])
async def list_meta_fields(
    session: SessionDep, slug: str, branch_id: BranchIdDep
) -> list[MetaFieldResponse]:
    return await meta_field_service.list_meta_fields(session, slug, branch_id)


@router.post("", response_model=MetaFieldResponse, status_code=201)
async def create_meta_field(
    session: SessionDep,
    slug: str,
    data: MetaFieldCreate,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> MetaFieldDefinition:
    mf = await meta_field_service.create_meta_field(session, slug, data, branch_id)
    await audit("meta_field.create", mf, payload=data)
    return mf


@router.get("/{meta_field_id}/usage", response_model=MetaFieldUsageResponse)
async def get_meta_field_usage(
    session: SessionDep,
    slug: str,
    meta_field_id: uuid.UUID,
    branch_id: BranchIdDep,
) -> MetaFieldUsageResponse:
    """Values and events a delete of this field would clear."""
    return await meta_field_service.get_meta_field_usage(session, slug, meta_field_id, branch_id)


@router.patch("/{meta_field_id}", response_model=MetaFieldResponse)
async def update_meta_field(
    session: SessionDep,
    slug: str,
    meta_field_id: uuid.UUID,
    data: MetaFieldUpdate,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> MetaFieldDefinition:
    mf = await meta_field_service.update_meta_field(session, slug, meta_field_id, data, branch_id)
    await audit("meta_field.update", mf, payload=data.model_dump(exclude_unset=True))
    return mf


@router.delete("/{meta_field_id}", status_code=204)
async def delete_meta_field(
    session: SessionDep,
    slug: str,
    meta_field_id: uuid.UUID,
    _current_user: EditorUserDep,
    audit: AuditDep,
    branch_id: BranchIdDep,
) -> None:
    name = await meta_field_service.delete_meta_field(session, slug, meta_field_id, branch_id)
    await audit("meta_field.delete", target_id=meta_field_id, target_name=name)
