import uuid

from fastapi import APIRouter, HTTPException, Query
from pydantic import ValidationError

from tripl.api.audit import AuditDep
from tripl.api.deps import EditorUserDep, SessionDep
from tripl.models.fact_table import FactTable
from tripl.schemas.fact_table import (
    FactTableColumnSchema,
    FactTableCreate,
    FactTableListResponse,
    FactTablePreviewRequest,
    FactTablePreviewResponse,
    FactTableResponse,
    FactTableUpdate,
)
from tripl.schemas.pagination import Offset
from tripl.schemas.text_filters import FreeTextFilter
from tripl.services.metrics import fact_table_introspection_service, fact_table_service
from tripl.services.projects.project_lookup import resolve_project_id

router = APIRouter(prefix="/projects/{slug}/fact-tables", tags=["fact-tables"])


@router.get("", response_model=FactTableListResponse)
async def list_fact_tables(
    session: SessionDep,
    slug: str,
    # FreeTextFilter: binds into an ILIKE, so a NUL aborts inside asyncpg
    # before SQL runs.
    search: FreeTextFilter | None = None,
    offset: Offset = 0,
    limit: int = Query(200, ge=1, le=1000),
) -> FactTableListResponse:
    items, total = await fact_table_service.list_fact_table_items(
        session,
        slug,
        search=search,
        offset=offset,
        limit=limit,
    )
    return FactTableListResponse(items=items, total=total)


@router.post("", response_model=FactTableResponse, status_code=201)
async def create_fact_table(
    session: SessionDep,
    slug: str,
    data: FactTableCreate,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> FactTable:
    fact_table = await fact_table_service.create_fact_table(session, slug, data)
    await audit("fact_table.create", fact_table, payload=data)
    return fact_table


# Declared before the parametric ``/{fact_table_id}`` routes so the static
# ``/preview`` path is never shadowed.
@router.post("/preview", response_model=FactTablePreviewResponse)
async def preview_fact_table(
    session: SessionDep,
    slug: str,
    payload: FactTablePreviewRequest,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> FactTablePreviewResponse:
    """Read the column shape of a candidate fact-table SELECT (editor-gated).

    Reads the query's columns and identifier candidates; no rows are returned
    and nothing is persisted. The run is recorded in the audit log.
    """
    project_id = await resolve_project_id(session, slug)
    # Audit preview runs with their SQL: previews execute editor-authored SQL
    # against warehouse credentials without persisting a row, so recording the
    # SQL keeps every warehouse query attributable.
    await audit(
        "fact_table.preview",
        payload={"data_source_id": str(payload.data_source_id), "sql": payload.sql},
    )
    result = await fact_table_introspection_service.introspect_fact_table(
        session,
        project_id=project_id,
        data_source_id=payload.data_source_id,
        sql=payload.sql,
        timestamp_column=payload.timestamp_column,
    )

    # Column names exceeding 255 chars raise pydantic ValidationError inside
    # the handler (which would surface as 500). Return 400 instead of truncating
    # because column names key the saved allowlist and must match the warehouse.
    try:
        columns = [
            FactTableColumnSchema(
                name=column.name,
                type=column.type,
                native_type=column.native_type,
            )
            for column in result.columns
        ]
    except ValidationError as exc:
        raise HTTPException(
            status_code=400,
            detail=(
                "This query projects a column tripl cannot describe; alias it to a shorter name."
            ),
        ) from exc
    return FactTablePreviewResponse(
        columns=columns,
        identifier_candidates=list(result.identifier_candidates),
    )


@router.get("/{fact_table_id}", response_model=FactTableResponse)
async def get_fact_table(
    session: SessionDep,
    slug: str,
    fact_table_id: uuid.UUID,
) -> FactTable:
    return await fact_table_service.get_fact_table(session, slug, fact_table_id)


@router.patch("/{fact_table_id}", response_model=FactTableResponse)
async def update_fact_table(
    session: SessionDep,
    slug: str,
    fact_table_id: uuid.UUID,
    data: FactTableUpdate,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> FactTable:
    fact_table = await fact_table_service.update_fact_table(session, slug, fact_table_id, data)
    await audit("fact_table.update", fact_table, payload=data.model_dump(exclude_unset=True))
    return fact_table


@router.delete("/{fact_table_id}", status_code=204)
async def delete_fact_table(
    session: SessionDep,
    slug: str,
    fact_table_id: uuid.UUID,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> None:
    name = await fact_table_service.delete_fact_table(session, slug, fact_table_id)
    await audit("fact_table.delete", target_id=fact_table_id, target_name=name)
