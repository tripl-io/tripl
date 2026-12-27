import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from tripl.api.audit import AuditDep
from tripl.api.deps import (
    BranchIdDep,
    CurrentUserDep,
    EditorUserDep,
    SessionDep,
    get_editor_user,
)
from tripl.models.event import Event, EventStatus
from tripl.models.user import User
from tripl.schemas.event import (
    MAX_IDENTITY_LOOKUP_NAMES,
    EventBulkDelete,
    EventBulkUpdate,
    EventChangeResponse,
    EventCreate,
    EventIdentityHoldersResponse,
    EventListResponse,
    EventMove,
    EventMutationResponse,
    EventReorder,
    EventResponse,
    EventUpdate,
    EventWarehouseSqlResponse,
)
from tripl.schemas.pagination import Offset
from tripl.schemas.text_filters import FreeTextFilter
from tripl.schemas.variable import EventPropertyResponse
from tripl.services.audit import audit_service
from tripl.services.events import event_service, event_warehouse_sql_service, variable_service

router = APIRouter(prefix="/projects/{slug}/events", tags=["events"])
# For the two routes that only permute ``Event.order`` and are deliberately not
# audited (see reorder_events / move_event). The routes that record take the
# same gate as an ``EditorUserDep`` parameter.
_editor_required = [Depends(get_editor_user)]


def event_create_audit_payload(
    data: EventCreate,
    *,
    extra: dict[str, object] | None = None,
) -> dict[str, object]:
    """Build the bounded ``event.create`` audit payload.

    Replaces unbounded ``field_values`` and ``meta_values`` lists with counts so
    a single audit row cannot store megabytes. Shared by ``reconciliation.py``;
    ``extra`` is merged first so callers cannot shadow created event fields.
    """
    return {
        **(extra or {}),
        **data.model_dump(mode="json", exclude={"field_values", "meta_values"}),
        "field_value_count": len(data.field_values),
        "meta_value_count": len(data.meta_values),
    }


def _update_payload(data: EventUpdate) -> dict[str, object]:
    """Same size guard as ``event_create_audit_payload``, keeping ``exclude_unset`` so the
    row still reports exactly the fields the client sent — and two booleans so it
    still says the field or meta values were rewritten."""
    return {
        **data.model_dump(mode="json", exclude_unset=True, exclude={"field_values", "meta_values"}),
        "field_values_replaced": data.field_values is not None,
        "meta_values_replaced": data.meta_values is not None,
    }


@router.get("", response_model=EventListResponse)
async def list_events(
    session: SessionDep,
    user: CurrentUserDep,
    slug: str,
    branch_id: BranchIdDep,
    event_type_id: uuid.UUID | None = None,
    # FreeTextFilter (not str): free-text filters bind straight into Postgres
    # parameters. A NUL aborts inside asyncpg before SQL runs, so a plain ``str``
    # would answer 500.
    search: FreeTextFilter | None = None,
    # Typed as EventStatus (matching the native Postgres enum) so invalid values
    # return 422 at validation instead of failing in the DB driver.
    status: Annotated[list[EventStatus] | None, Query()] = None,
    tag: FreeTextFilter | None = None,
    silent_since_days: int | None = Query(None, ge=0, le=3650),
    # The complement of `silent_since_days`: events seen within the last N days.
    active_since_days: int | None = Query(None, ge=0, le=3650),
    # Filter by review flag (independent of status=in_review); omit for any.
    reviewed: bool | None = None,
    # True filters to events with an unanswered comment thread (including
    # lapsed snoozes), False to those with none; omit for any. Twin-aware so
    # branch reads resolve threads stored on main.
    has_open_questions: bool | None = None,
    field_value: FreeTextFilter | None = None,
    meta_value: FreeTextFilter | None = None,
    field_filter: Annotated[
        list[FreeTextFilter] | None,
        Query(description="Per-column field filter formatted as `name=value` (repeatable)."),
    ] = None,
    meta_filter: Annotated[
        list[FreeTextFilter] | None,
        Query(description="Per-column meta-field filter formatted as `name=value` (repeatable)."),
    ] = None,
    # Filter to events carrying this property (by id or name on the branch).
    property: Annotated[
        FreeTextFilter | None,
        Query(description="Property id or name: only events whose property list carries it."),
    ] = None,
    # "Events I own": ``me`` is the caller, resolved here, so a client needs
    # no user id to ask; a user id names anyone else. Omit for "any owner".
    owner: Annotated[
        FreeTextFilter | None,
        Query(
            description=(
                "`me` or a user id: only events with this owner. `none`: only events nobody owns."
            )
        ),
    ] = None,
    # Events the caller watches (an unmuted subscription); False keeps the
    # rest. Omit for "any".
    watched: Annotated[
        bool | None,
        Query(description="True: only events you watch. False: only those you do not."),
    ] = None,
    offset: Offset = 0,
    # Must stay >= 10000 to match ``EVENTS_ID_FETCH_PAGE_SIZE`` in
    # frontend/src/pages/events/useEventsQuery.ts (bulk select-all and CSV
    # export); lowering this cap returns 422 on export. Rows must remain full
    # ``EventListItemResponse`` because CSV export reads tags and field/meta values.
    limit: int = Query(200, ge=1, le=10000),
    # "catalog" keeps manual/creation order; "volume" sorts by 24h EventMetric
    # volume descending; "health" sorts least healthy first (main only; 400 on a branch).
    order_by: Literal["catalog", "volume", "health"] = Query("catalog"),
) -> EventListResponse:
    unowned = owner is not None and owner.strip().lower() == "none"
    owner_id = None if unowned else _owner_filter(owner, user)
    parsed_field_filters = _parse_column_filters(field_filter, param="field_filter")
    parsed_meta_filters = _parse_column_filters(meta_filter, param="meta_filter")
    items, total = await event_service.list_events(
        session,
        slug,
        event_type_id,
        search,
        [member.value for member in status] if status else None,
        tag,
        offset,
        limit,
        silent_since_days=silent_since_days,
        field_value=field_value,
        meta_value=meta_value,
        field_filters=parsed_field_filters,
        meta_filters=parsed_meta_filters,
        reviewed=reviewed,
        has_open_questions=has_open_questions,
        branch_id=branch_id,
        order_by=order_by,
        property_ref=property,
        owner_id=owner_id,
        unowned=unowned,
        active_since_days=active_since_days,
        watched_by=user.id if watched is not None else None,
        watched=watched,
    )
    return EventListResponse(items=items, total=total)


def _parse_column_filters(
    raw_filters: list[str] | None,
    *,
    param: str,
) -> list[tuple[str, str]] | None:
    """Parse repeatable `name=value` column filters, skipping empty values."""
    if not raw_filters:
        return None
    parsed: list[tuple[str, str]] = []
    for raw in raw_filters:
        name, sep, value = raw.partition("=")
        clean_name = name.strip()
        if sep == "" or not clean_name:
            raise HTTPException(
                status_code=422,
                detail=f"{param} entries must be formatted as name=value",
            )
        if value == "":
            continue
        parsed.append((clean_name, value))
    return parsed or None


def _owner_filter(owner: str | None, user: User) -> uuid.UUID | None:
    """``me`` is the caller; anything else must be a user id (422 if not)."""
    if owner is None:
        return None
    value = owner.strip()
    if value.lower() == "me":
        return user.id
    try:
        return uuid.UUID(value)
    except ValueError:
        raise HTTPException(status_code=422, detail="owner must be `me` or a user id") from None


@router.get("/tags", response_model=list[str])
async def list_tags(session: SessionDep, slug: str, branch_id: BranchIdDep) -> list[str]:
    return await event_service.list_tags(session, slug, branch_id)


@router.get("/by-names", response_model=EventIdentityHoldersResponse)
async def lookup_events_by_names(
    session: SessionDep,
    slug: str,
    branch_id: BranchIdDep,
    event_type_id: uuid.UUID,
    # Exact identities, repeated: ``?names=a&names=b``, checked with create's rule.
    names: Annotated[
        list[FreeTextFilter],
        Query(min_length=1, max_length=MAX_IDENTITY_LOOKUP_NAMES),
    ],
) -> EventIdentityHoldersResponse:
    return await event_service.identity_holders(
        session, slug, event_type_id=event_type_id, names=names, branch_id=branch_id
    )


@router.post("", response_model=EventMutationResponse, status_code=201)
async def create_event(
    session: SessionDep,
    slug: str,
    data: EventCreate,
    branch_id: BranchIdDep,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> Event:
    event = await event_service.create_event(
        session, slug, data, branch_id, user_id=current_user.id
    )
    # ``event.name``, not ``data.name``: a governing scan rule can generate the
    # name, and the audit row has to name the event that exists.
    await audit("event.create", event, payload=event_create_audit_payload(data))
    return event


@router.post("/bulk", response_model=list[EventResponse], status_code=201)
async def bulk_create_events(
    session: SessionDep,
    slug: str,
    data: list[EventCreate],
    branch_id: BranchIdDep,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> list[Event]:
    created = await event_service.bulk_create_events(
        session, slug, data, branch_id, user_id=current_user.id
    )
    # Ids only: these rows are alive, so their names are one GET away.
    await audit(
        "event.bulk_create",
        payload=audit_service.bulk_payload("event", [event.id for event in created]),
    )
    return created


@router.post("/bulk-delete", status_code=204)
async def bulk_delete_events(
    session: SessionDep,
    slug: str,
    data: EventBulkDelete,
    branch_id: BranchIdDep,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> None:
    # The service validates the ids, raises the 404 when one is missing, and
    # hands back (id, name) per deleted row — the division of labour
    # variables.py:delete_property documents.
    deleted = await event_service.bulk_delete_events(session, slug, data, branch_id)
    await audit(
        "event.bulk_delete",
        # Names, not just ids. After this request the ids resolve to nothing and
        # each event's change history went with it (FK ondelete=CASCADE), so the
        # names are the only readable trace of what was deleted.
        payload=audit_service.bulk_payload(
            "event",
            [event_id for event_id, _ in deleted],
            names=[name for _, name in deleted],
        ),
    )


@router.post("/bulk-update", status_code=204)
async def bulk_update_events(
    session: SessionDep,
    slug: str,
    data: EventBulkUpdate,
    branch_id: BranchIdDep,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> None:
    await event_service.bulk_update_events(session, slug, data, branch_id, user_id=current_user.id)
    await audit(
        "event.bulk_update",
        payload=audit_service.bulk_payload(
            "event",
            # Deduplicate preserving order because the service updates
            # ``set(data.event_ids)``; auditing raw duplicates would overcount.
            list(dict.fromkeys(data.event_ids)),
            # Use ``exclude_unset`` (not ``exclude_none``) so explicit
            # ``owner_id: null`` unassigns are audited while omitted fields stay out.
            extra=data.model_dump(mode="json", exclude_unset=True, exclude={"event_ids"}),
        ),
    )


# NOT audited, deliberately: reorder_events and move_event only permute
# ``Event.order``, which is display ordering with no plan semantics, and the
# events table's drag-to-reorder would file one audit row per drag.
@router.patch(
    "/reorder",
    response_model=list[EventResponse],
    dependencies=_editor_required,
)
async def reorder_events(
    session: SessionDep, slug: str, data: EventReorder, branch_id: BranchIdDep
) -> list[Event]:
    return await event_service.reorder_events(session, slug, data, branch_id)


@router.get("/{event_id}", response_model=EventResponse)
async def get_event(
    session: SessionDep, slug: str, event_id: uuid.UUID, branch_id: BranchIdDep
) -> Event:
    return await event_service.get_event(session, slug, event_id, branch_id, strict_branch=False)


@router.get("/{event_id}/properties", response_model=list[EventPropertyResponse])
async def list_event_properties(
    session: SessionDep, slug: str, event_id: uuid.UUID, branch_id: BranchIdDep
) -> list[EventPropertyResponse]:
    """List properties attached to an event.

    Edit per-event overrides via ``PUT /properties/{variable_id}/event-overrides/{event_id}``.
    """
    return await variable_service.list_event_properties(session, slug, event_id, branch_id)


@router.get("/{event_id}/warehouse-sql", response_model=EventWarehouseSqlResponse)
async def get_event_warehouse_sql(
    session: SessionDep, slug: str, event_id: uuid.UUID, branch_id: BranchIdDep
) -> EventWarehouseSqlResponse:
    """A query that selects this event's rows from the warehouse.

    Derived from the governing scan's source query and the event's field values
    on every request; nothing is stored and nothing runs.
    """
    return await event_warehouse_sql_service.get_event_warehouse_sql(
        session, slug, event_id, branch_id
    )


@router.get("/{event_id}/history", response_model=list[EventChangeResponse])
async def get_event_history(
    session: SessionDep, slug: str, event_id: uuid.UUID, branch_id: BranchIdDep
) -> list[dict[str, object]]:
    return await event_service.get_event_history(session, slug, event_id, branch_id)


@router.patch(
    "/{event_id}",
    response_model=EventMutationResponse,
)
async def update_event(
    session: SessionDep,
    slug: str,
    event_id: uuid.UUID,
    data: EventUpdate,
    branch_id: BranchIdDep,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> Event:
    event = await event_service.update_event(
        session, slug, event_id, data, branch_id, user_id=current_user.id
    )
    # Audit rows outlive event deletion and record who/what/when/branch;
    # ``event_changes`` records tracked field diffs and cascades with the event.
    await audit("event.update", event, payload=_update_payload(data))
    return event


# Not audited, for the reason given above reorder_events: display order only.
@router.patch(
    "/{event_id}/move",
    response_model=EventResponse,
    dependencies=_editor_required,
)
async def move_event(
    session: SessionDep,
    slug: str,
    event_id: uuid.UUID,
    data: EventMove,
    branch_id: BranchIdDep,
) -> Event:
    return await event_service.move_event(session, slug, event_id, data, branch_id)


@router.delete("/{event_id}", status_code=204)
async def delete_event(
    session: SessionDep,
    slug: str,
    event_id: uuid.UUID,
    branch_id: BranchIdDep,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> None:
    # ``event_changes`` cascades on delete, so the deleted event's name returned
    # by the service is the only surviving audit record of what was removed.
    name = await event_service.delete_event(session, slug, event_id, branch_id)
    await audit("event.delete", target_id=event_id, target_name=name)
