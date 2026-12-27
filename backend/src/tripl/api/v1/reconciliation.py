from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import inspect as sa_inspect

from tripl.api.audit import Audit, AuditDep
from tripl.api.deps import BranchIdDep, EditorUserDep, SessionDep
from tripl.api.v1.events import event_create_audit_payload
from tripl.context import no_bound_branch
from tripl.models.domain_enums import ShadowEventStatus
from tripl.schemas.pagination import Offset
from tripl.schemas.reconciliation import (
    CoverageResponse,
    DeadEventListResponse,
    ShadowEventAcceptRequest,
    ShadowEventAcceptResponse,
    ShadowEventBatchRequest,
    ShadowEventBatchResponse,
    ShadowEventDismissResponse,
    ShadowEventListResponse,
)
from tripl.schemas.text_filters import FreeTextFilter
from tripl.services.audit import audit_service
from tripl.services.events import reconciliation_service
from tripl.services.events.reconciliation_service import (
    DeadEventArchiveRequest,
    DeadEventArchiveResponse,
    ShadowEventAcceptResult,
    ShadowEventDismissResult,
)

router = APIRouter(prefix="/projects/{slug}/reconciliation", tags=["reconciliation"])


@router.get("/shadow-events", response_model=ShadowEventListResponse)
async def list_shadow_events(
    session: SessionDep,
    slug: str,
    status: Annotated[ShadowEventStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    # True paging for the inbox; rows are ordered busiest first, ties
    # by id, so consecutive pages neither repeat nor skip a row.
    offset: Offset = 0,
    # Matches the event name anywhere in it, over the whole list (not a page).
    search: Annotated[FreeTextFilter | None, Query(max_length=200)] = None,
) -> ShadowEventListResponse:
    return await reconciliation_service.list_shadow_events(
        session,
        slug,
        status=status,
        limit=limit,
        offset=offset,
        search=search,
    )


async def _audit_accept(audit: Audit, result: ShadowEventAcceptResult) -> None:
    candidate = result.candidate
    if result.event_create is None:
        # Linked to an existing event, so there is no ``event.create`` to record.
        # The candidate's ``resolved_by``/``resolved_at`` cannot replace this row:
        # the candidate is deleted with its scan config.
        await audit(
            "shadow_event.link",
            target_type="shadow_event_candidate",
            target_id=candidate.id,
            target_name=candidate.event_name,
            payload={
                "linked_event_id": result.event.id,
                "linked_event_name": result.event.name,
                "observed_count": candidate.observed_count,
                "scan_config_id": candidate.scan_config_id,
                "event_type_id": candidate.event_type_id,
            },
        )
        return
    # Audited as ``event.create`` (matching POST /events) so event-creation
    # queries include accepted shadow events, with ``accepted_from`` in payload
    # distinguishing the source.
    await audit(
        "event.create",
        # ``result.event.name``, not the requested name: a governing scan rule can
        # rename it, and the row has to name the event that exists.
        result.event,
        payload=event_create_audit_payload(
            result.event_create,
            extra={
                "accepted_from": {
                    "shadow_candidate_id": candidate.id,
                    # The scan identity the event now carries as ``source_name``.
                    # It is the whole reason this row is not a plain create: it
                    # says the plan was changed to match observed traffic, and
                    # names the traffic.
                    "source_name": candidate.event_name,
                    "observed_count": candidate.observed_count,
                    "scan_config_id": candidate.scan_config_id,
                }
            },
        ),
    )


async def _audit_dismiss(audit: Audit, result: ShadowEventDismissResult) -> None:
    candidate = result.candidate
    # Its own action, because no event is created. The candidate's
    # ``resolved_by``/``resolved_at`` cannot replace this row: the candidate is
    # deleted with its scan config. Candidates have no branch, but the batch route
    # binds one for the rows it accepts.
    with no_bound_branch():
        await audit(
            "shadow_event.dismiss",
            target_type="shadow_event_candidate",
            target_id=candidate.id,
            # The scan identity, which is all this candidate ever was.
            target_name=candidate.event_name,
            payload={
                # What makes a dismissal reviewable once the candidate row is gone.
                # ``observed_count`` is the LATEST collection run's count (its
                # chunks added up), not a total over the seen-span below it — the
                # collector re-collects windows, so summing would double-count (see
                # the column's own comment). The pair still answers "was this busy,
                # and for how long", which is the question a reader has.
                "observed_count": candidate.observed_count,
                "first_seen_at": candidate.first_seen_at,
                "last_seen_at": candidate.last_seen_at,
                "scan_config_id": candidate.scan_config_id,
                "event_type_id": candidate.event_type_id,
            },
        )


@router.post(
    "/shadow-events/{candidate_id}/accept",
    response_model=ShadowEventAcceptResponse,
)
async def accept_shadow_event(
    session: SessionDep,
    slug: str,
    candidate_id: uuid.UUID,
    payload: ShadowEventAcceptRequest,
    branch_id: BranchIdDep,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> ShadowEventAcceptResponse:
    result = await reconciliation_service.accept_shadow_event(
        session,
        slug,
        candidate_id,
        payload,
        user_id=current_user.id,
        branch_id=branch_id,
    )
    await _audit_accept(audit, result)
    return result.response


@router.post(
    "/shadow-events/{candidate_id}/dismiss",
    response_model=ShadowEventDismissResponse,
)
async def dismiss_shadow_event(
    session: SessionDep,
    slug: str,
    candidate_id: uuid.UUID,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> ShadowEventDismissResponse:
    result = await reconciliation_service.dismiss_shadow_event(
        session,
        slug,
        candidate_id,
        user_id=current_user.id,
    )
    await _audit_dismiss(audit, result)
    return result.response


@router.post("/shadow-events/batch", response_model=ShadowEventBatchResponse)
async def batch_shadow_events(
    session: SessionDep,
    slug: str,
    payload: ShadowEventBatchRequest,
    branch_id: BranchIdDep,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> ShadowEventBatchResponse:
    """Accept or dismiss many inbox rows in one request.

    Each row is handled and audited exactly as its single route would, and a
    refused row is reported in ``results`` without stopping the rest.
    """

    # A refused row rolls the session back, which expires every loaded object,
    # the signed-in user included; the audit row reads it, so it is re-read
    # first rather than lazy-loaded from async code.
    async def reload_user() -> None:
        if sa_inspect(current_user).expired_attributes:
            await session.refresh(current_user)

    async def on_accepted(result: ShadowEventAcceptResult) -> None:
        await reload_user()
        await _audit_accept(audit, result)

    async def on_dismissed(result: ShadowEventDismissResult) -> None:
        await reload_user()
        await _audit_dismiss(audit, result)

    results = await reconciliation_service.batch_shadow_events(
        session,
        slug,
        payload,
        user_id=current_user.id,
        branch_id=branch_id,
        on_accepted=on_accepted,
        on_dismissed=on_dismissed,
    )
    succeeded = sum(1 for row in results if row.ok)
    return ShadowEventBatchResponse(
        results=results, succeeded=succeeded, failed=len(results) - succeeded
    )


@router.get("/dead-events", response_model=DeadEventListResponse)
async def list_dead_events(
    session: SessionDep,
    slug: str,
    days: Annotated[int, Query(ge=1, le=365)] = reconciliation_service.DEFAULT_DEAD_EVENT_DAYS,
) -> DeadEventListResponse:
    return await reconciliation_service.list_dead_events(session, slug, days=days)


@router.post("/dead-events/archive", response_model=DeadEventArchiveResponse)
async def archive_dead_events(
    session: SessionDep,
    slug: str,
    payload: DeadEventArchiveRequest,
    branch_id: BranchIdDep,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> DeadEventArchiveResponse:
    result = await reconciliation_service.archive_dead_events(
        session,
        slug,
        payload,
        user_id=current_user.id,
        branch_id=branch_id,
    )
    # Audited as ``event.bulk_update`` (same write as POST /events/bulk-update).
    # Recorded in the router, not the service: scan code calls services but never
    # ``api``, so a scan cannot fill the audit log. ``BranchIdDep`` supplies the
    # branch.
    await audit(
        "event.bulk_update",
        # ``result.event_ids`` is the service's deduplicated list, so ``count``
        # is the number of events actually moved and matches what the response
        # echoed to the caller.
        payload=audit_service.bulk_payload(
            "event",
            result.event_ids,
            extra={"status": result.status.value},
        ),
    )
    return result


@router.get("/coverage", response_model=CoverageResponse)
async def get_coverage(
    session: SessionDep,
    slug: str,
    days: Annotated[int, Query(ge=1, le=180)] = reconciliation_service.DEFAULT_COVERAGE_DAYS,
    scan_config_id: Annotated[uuid.UUID | None, Query()] = None,
) -> CoverageResponse:
    return await reconciliation_service.get_coverage(
        session,
        slug,
        days=days,
        scan_config_id=scan_config_id,
    )
