import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from tripl.api.audit import AuditDep
from tripl.api.deps import EditorUserDep, SessionDep, get_editor_user
from tripl.models.domain_enums import MetricKind, MetricStatus
from tripl.models.metric_definition import MetricDefinition
from tripl.schemas.metric_definition import (
    FactOperand,
    FactOperandPreviewResponse,
    MetricCollectNowResponse,
    MetricDefinitionBulkUpdate,
    MetricDefinitionCreate,
    MetricDefinitionDetailResponse,
    MetricDefinitionListResponse,
    MetricDefinitionMove,
    MetricDefinitionReorder,
    MetricDefinitionResponse,
    MetricDefinitionUpdate,
    MetricGeneratedSqlResponse,
    MetricPreviewRequest,
    MetricPreviewResponse,
    MetricSeriesPreviewRequest,
)
from tripl.schemas.metric_series import (
    MetricBreakdownsResponse,
    MetricSeriesResponse,
    MetricVersionSeriesResponse,
)
from tripl.schemas.pagination import Offset
from tripl.schemas.text_filters import FreeTextFilter
from tripl.services.audit import audit_service
from tripl.services.metrics import (
    metric_definition_service,
    metric_preview_service,
    metric_series_service,
)

router = APIRouter(prefix="/projects/{slug}/metrics", tags=["metrics-catalog"])
_editor_required = [Depends(get_editor_user)]

TimeFrom = Annotated[datetime | None, Query(alias="from")]
TimeTo = Annotated[datetime | None, Query(alias="to")]


@router.get("", response_model=MetricDefinitionListResponse)
async def list_metric_definitions(
    session: SessionDep,
    slug: str,
    status: Annotated[list[MetricStatus] | None, Query()] = None,
    kind: MetricKind | None = None,
    # FreeTextFilter: binds into an ILIKE, so a NUL aborts inside asyncpg
    # before SQL runs.
    search: FreeTextFilter | None = None,
    reviewed: bool | None = None,
    owner_id: uuid.UUID | None = None,
    # Filter to metrics reading this fact table as either operand.
    fact_table_id: uuid.UUID | None = None,
    offset: Offset = 0,
    limit: int = Query(200, ge=1, le=1000),
) -> MetricDefinitionListResponse:
    items, total = await metric_definition_service.list_metric_definitions_enriched(
        session,
        slug,
        status=status,
        kind=kind,
        search=search,
        reviewed=reviewed,
        owner_id=owner_id,
        fact_table_id=fact_table_id,
        offset=offset,
        limit=limit,
    )
    active_total = await metric_definition_service.count_active_metric_definitions(
        session, slug, kind=kind, search=search
    )
    return MetricDefinitionListResponse(items=items, total=total, active_total=active_total)


@router.post(
    "",
    response_model=MetricDefinitionResponse,
    status_code=201,
)
async def create_metric_definition(
    session: SessionDep,
    slug: str,
    data: MetricDefinitionCreate,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> MetricDefinition:
    metric = await metric_definition_service.create_metric_definition(session, slug, data)
    await audit("metric_definition.create", metric, payload=data)
    return metric


@router.post("/bulk-update", status_code=204)
async def bulk_update_metric_definitions(
    session: SessionDep,
    slug: str,
    data: MetricDefinitionBulkUpdate,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> None:
    # A comment and not a docstring: FastAPI publishes a route docstring as the
    # operation ``description``, and this operation has none in the checked-in
    # ``backend/openapi.json``.
    await metric_definition_service.bulk_update_metric_definitions(session, slug, data)
    await audit(
        "metric_definition.bulk_update",
        # No single target: one row stands for the whole selection, which is why
        # the ids live in the payload.
        payload=audit_service.bulk_payload(
            "metric",
            # Deduplicated: the service updates ``set(data.metric_ids)``.
            list(dict.fromkeys(data.metric_ids)),
            # ``exclude_unset`` mirrors the service's own update, so an explicit
            # ``owner_id: null`` (unassign) stays in the row.
            extra=data.model_dump(mode="json", exclude_unset=True, exclude={"metric_ids"}),
        ),
    )


@router.post("/preview", response_model=MetricPreviewResponse)
async def preview_metric_sql(
    session: SessionDep,
    slug: str,
    data: MetricPreviewRequest,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> MetricPreviewResponse:
    """Dry-run a SQL metric query without persisting anything (editor required).

    Runs up to the last 50 buckets (hard-capped at 200 rows) under read-only SQL
    validation. Returns 200 with ``error`` set for query or warehouse errors,
    and 404 if the data source is unknown or belongs to another project.
    """
    # Audited for the reason given in ``fact_tables.preview_fact_table``: the SQL
    # runs under a warehouse credential and leaves no stored object behind. Every
    # preview route in this file must write such an audit row.
    await audit(
        "metric.preview",
        target_type="metric_definition",
        payload={"data_source_id": str(data.data_source_id), "sql": data.sql},
    )
    return await metric_preview_service.preview_sql_metric(session, slug, data)


@router.post("/fact-preview", response_model=FactOperandPreviewResponse)
async def preview_fact_operand(
    session: SessionDep,
    slug: str,
    data: FactOperand,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> FactOperandPreviewResponse:
    """Dry-run one fact operand's filters without persisting anything (editor required).

    Compiles filters for the fact table's dialect and executes a 1-row check
    over a recent window. Returns 200 with ``error`` set on filter/SQL errors,
    and 404 for an unknown project or fact table.
    """
    # The SQL here is a FRAGMENT the server compiles against a SAVED fact
    # table's query, not free-text the caller hands to the warehouse whole — but
    # it still selects rows under that table's credential, and it still stores
    # nothing, so it gets the same trail for the same reason.
    await audit(
        "metric.fact_preview",
        target_type="fact_table",
        target_id=data.fact_table_id,
        payload=data.model_dump(mode="json"),
    )
    return await metric_preview_service.preview_fact_operand(session, slug, data)


@router.post("/series-preview", response_model=MetricPreviewResponse)
async def preview_metric_series(
    session: SessionDep,
    slug: str,
    data: MetricSeriesPreviewRequest,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> MetricPreviewResponse:
    """Dry-run a fact or event-composition metric series without persisting (editor required).

    A fact metric aggregates its last closed buckets: up to 50 within 31 days, but at
    least 8 on a coarse interval. An event composition uses already collected event counts
    and queries the warehouse only for a distinct-user denominator.
    Returns 200 with ``error`` set on query errors, 404 for an unknown fact table or data
    source, and 422 for an event or event type outside the project.
    """
    # Audited with the other previews: a fact draft's filters run under a
    # warehouse credential and leave no stored object behind.
    await audit(
        "metric.series_preview",
        target_type="metric_definition",
        payload=data.model_dump(mode="json"),
    )
    return await metric_preview_service.preview_metric_series(session, slug, data)


@router.patch(
    "/reorder",
    response_model=list[MetricDefinitionResponse],
    dependencies=_editor_required,
)
async def reorder_metric_definitions(
    session: SessionDep,
    slug: str,
    data: MetricDefinitionReorder,
) -> list[MetricDefinition]:
    return await metric_definition_service.reorder_metric_definitions(session, slug, data)


@router.get("/{metric_id}", response_model=MetricDefinitionDetailResponse)
async def get_metric_definition(
    session: SessionDep,
    slug: str,
    metric_id: uuid.UUID,
) -> MetricDefinitionDetailResponse:
    return await metric_definition_service.get_metric_definition_enriched(session, slug, metric_id)


@router.get("/{metric_id}/generated-sql", response_model=MetricGeneratedSqlResponse)
async def get_metric_generated_sql(
    session: SessionDep,
    slug: str,
    metric_id: uuid.UUID,
) -> MetricGeneratedSqlResponse:
    """Return a saved fact metric's primary dependency-batch SQL without running it.

    Same gate as ``GET /{metric_id}``: anyone who can read the metric. The SQL is
    compiled from config that read already returns and nothing executes.
    """
    return await metric_preview_service.get_saved_fact_metric_sql(
        session,
        slug,
        metric_id,
    )


# Series reads live under the two-segment ``/{metric_id}/...`` templates, which
# never overlap the single-segment ``/{metric_id}`` CRUD route or the static
# ``/reorder`` / ``/bulk-update`` routes.
@router.get("/{metric_id}/series", response_model=MetricSeriesResponse)
async def get_metric_series(
    session: SessionDep,
    slug: str,
    metric_id: uuid.UUID,
    time_from: TimeFrom = None,
    time_to: TimeTo = None,
) -> MetricSeriesResponse:
    return await metric_series_service.get_metric_series(
        session,
        slug,
        metric_id,
        time_from=time_from,
        time_to=time_to,
    )


@router.get("/{metric_id}/breakdowns", response_model=MetricBreakdownsResponse)
async def get_metric_breakdowns(
    session: SessionDep,
    slug: str,
    metric_id: uuid.UUID,
    column: FreeTextFilter | None = None,
    time_from: TimeFrom = None,
    time_to: TimeTo = None,
) -> MetricBreakdownsResponse:
    return await metric_series_service.get_metric_breakdowns(
        session,
        slug,
        metric_id,
        column=column,
        time_from=time_from,
        time_to=time_to,
    )


@router.get("/{metric_id}/versions", response_model=MetricVersionSeriesResponse)
async def get_metric_version_series(
    session: SessionDep,
    slug: str,
    metric_id: uuid.UUID,
    time_from: TimeFrom = None,
    time_to: TimeTo = None,
) -> MetricVersionSeriesResponse:
    return await metric_series_service.get_metric_version_series(
        session,
        slug,
        metric_id,
        time_from=time_from,
        time_to=time_to,
    )


@router.post(
    "/{metric_id}/collect",
    response_model=MetricCollectNowResponse,
    status_code=202,
)
async def collect_metric_now(
    session: SessionDep,
    slug: str,
    metric_id: uuid.UUID,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> MetricCollectNowResponse:
    """Queue an immediate metric backfill collection (202; editor required).

    SQL and event-composition metrics collect alone. A fact metric, even a draft, also
    collects the active fact metrics linked to it through shared fact tables, directly or
    through another metric, up to 25 metrics in all. Returns 404 if unknown, 400 if a fact
    or SQL metric has no interval, 409 if a collection is already running or being
    dispatched, and 503 if the job could not be queued.
    """
    result = await metric_definition_service.trigger_metric_collection(session, slug, metric_id)
    # Fetch the metric name for the audit entry after the trigger succeeds so
    # 404 paths avoid an extra lookup.
    collected = await metric_definition_service.get_metric_definition(session, slug, metric_id)
    await audit(
        "metric_definition.collect",
        target_id=metric_id,
        target_name=collected.name,
        payload={
            "window_from": result.window_from.isoformat() if result.window_from else None,
            "window_to": result.window_to.isoformat() if result.window_to else None,
        },
    )
    return result


@router.patch("/{metric_id}", response_model=MetricDefinitionResponse)
async def update_metric_definition(
    session: SessionDep,
    slug: str,
    metric_id: uuid.UUID,
    data: MetricDefinitionUpdate,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> MetricDefinition:
    metric = await metric_definition_service.update_metric_definition(
        session, slug, metric_id, data
    )
    await audit("metric_definition.update", metric, payload=data.model_dump(exclude_unset=True))
    return metric


@router.patch(
    "/{metric_id}/move",
    response_model=MetricDefinitionResponse,
    dependencies=_editor_required,
)
async def move_metric_definition(
    session: SessionDep,
    slug: str,
    metric_id: uuid.UUID,
    data: MetricDefinitionMove,
) -> MetricDefinition:
    return await metric_definition_service.move_metric_definition(session, slug, metric_id, data)


@router.delete("/{metric_id}", status_code=204)
async def delete_metric_definition(
    session: SessionDep,
    slug: str,
    metric_id: uuid.UUID,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> None:
    name = await metric_definition_service.delete_metric_definition(session, slug, metric_id)
    await audit("metric_definition.delete", target_id=metric_id, target_name=name)
