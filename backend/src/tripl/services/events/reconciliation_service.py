"""Plan-reality reconciliation: shadow event inbox, dead events, coverage."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import ColumnElement, and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.dead_events import DEAD_EVENT_DAYS, dead_event_clause
from tripl.models.coverage_metric import CoverageMetric
from tripl.models.event import Event, EventStatus
from tripl.models.event_type import EventType
from tripl.models.scan_config import ScanConfig
from tripl.models.shadow_event_candidate import (
    SHADOW_STATUS_ACCEPTED,
    SHADOW_STATUS_DISMISSED,
    SHADOW_STATUS_NEW,
    ShadowEventCandidate,
)
from tripl.schemas.event import EventBulkUpdate, EventCreate
from tripl.schemas.reconciliation import (
    CoverageBucket,
    CoverageResponse,
    CoverageSummary,
    DeadEventItem,
    DeadEventListResponse,
    ShadowEventAcceptRequest,
    ShadowEventAcceptResponse,
    ShadowEventBatchItemResult,
    ShadowEventBatchRequest,
    ShadowEventCandidateResponse,
    ShadowEventDismissResponse,
    ShadowEventListResponse,
)
from tripl.services.events import event_service
from tripl.services.events.shadow_identity import held_by_catalog_event, scan_identity_column
from tripl.services.plan.plan_branch_lookup import resolve_branch_id
from tripl.services.projects.project_lookup import resolve_project_id

# The Dead events page's default window: the one the weekly digest counts with.
DEFAULT_DEAD_EVENT_DAYS = DEAD_EVENT_DAYS
DEFAULT_COVERAGE_DAYS = 14

# Terminal lifecycle states a dead event may be retired into. Kept here (rather
# than in tripl.schemas.reconciliation) so the bulk-archive request/response
# travel with the service that owns the behaviour.
_ARCHIVE_STATUSES = (EventStatus.deprecated, EventStatus.archived)


class DeadEventArchiveRequest(BaseModel):
    """Bulk-retire request for dead events.

    ``status`` is constrained to the two terminal lifecycle states so the
    action can only deprecate or archive — never resurrect — an event.
    """

    event_ids: list[uuid.UUID] = Field(min_length=1)
    status: EventStatus = EventStatus.archived

    @field_validator("status")
    @classmethod
    def _validate_terminal_status(cls, value: EventStatus) -> EventStatus:
        if value not in _ARCHIVE_STATUSES:
            raise ValueError("status must be 'archived' or 'deprecated'")
        return value


class DeadEventArchiveResponse(BaseModel):
    event_ids: list[uuid.UUID]
    status: EventStatus
    archived_count: int


def _not_an_archived_identity(project_id: uuid.UUID) -> ColumnElement[bool]:
    """Exclude candidates whose scan identity belongs to an archived event.

    Correlates on ``event_type_id`` (matching ``uq_event_scan_identity`` and
    ``GenerationResult.archived_identities``) so an archived type-A event never
    hides a type-B candidate. NULL ``event_type_id`` matches project-wide.
    """
    return ~(
        select(Event.id)
        .where(
            Event.project_id == project_id,
            Event.status == EventStatus.archived,
            # Candidates with no resolved event type match project-wide.
            or_(
                ShadowEventCandidate.event_type_id.is_(None),
                Event.event_type_id == ShadowEventCandidate.event_type_id,
            ),
            # Match ``source_name`` or ``name`` via ``scan_identity_column()``
            # to mirror ``GenerationResult.archived_identities``, so archived
            # hand-created events with NULL ``source_name`` hide their candidates.
            scan_identity_column() == ShadowEventCandidate.event_name,
        )
        .exists()
    )


async def list_shadow_events(
    session: AsyncSession,
    slug: str,
    *,
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
    search: str | None = None,
) -> ShadowEventListResponse:
    project_id = await resolve_project_id(session, slug)
    # A ``new`` candidate an event now holds is not unmapped any more: the
    # collector resolves it on its next catalog sync (``shadow_identity``), and
    # until then the inbox must not offer what Accept could only link.
    not_archived = and_(
        _not_an_archived_identity(project_id),
        ~and_(ShadowEventCandidate.status == SHADOW_STATUS_NEW, held_by_catalog_event()),
    )

    query = (
        # Project ``display_name`` (falling back to ``name``) to match other UI surfaces.
        select(
            ShadowEventCandidate,
            ScanConfig.name,
            func.coalesce(EventType.display_name, EventType.name),
        )
        .join(ScanConfig, ScanConfig.id == ShadowEventCandidate.scan_config_id)
        .outerjoin(EventType, EventType.id == ShadowEventCandidate.event_type_id)
        .where(ShadowEventCandidate.project_id == project_id, not_archived)
        # ``id`` breaks ties so that pages are stable: many candidates share
        # an observed count, and an unordered tie could show one row on two
        # pages and another on none.
        .order_by(ShadowEventCandidate.observed_count.desc(), ShadowEventCandidate.id)
        .offset(offset)
        .limit(limit)
    )
    if status:
        query = query.where(ShadowEventCandidate.status == status)
    # Narrows the page and the total, never ``new_count``: that is the tab badge.
    needle = search.strip() if search else ""
    name_match = (
        (ShadowEventCandidate.event_name.icontains(needle, autoescape=True),) if needle else ()
    )
    if name_match:
        query = query.where(*name_match)

    rows = (await session.execute(query)).all()
    total = (
        await session.scalar(
            select(func.count(ShadowEventCandidate.id)).where(
                ShadowEventCandidate.project_id == project_id,
                not_archived,
                *((ShadowEventCandidate.status == status,) if status else ()),
                *name_match,
            )
        )
    ) or 0
    new_count = (
        await session.scalar(
            select(func.count(ShadowEventCandidate.id)).where(
                ShadowEventCandidate.project_id == project_id,
                ShadowEventCandidate.status == SHADOW_STATUS_NEW,
                not_archived,
            )
        )
    ) or 0

    items = [
        ShadowEventCandidateResponse(
            id=candidate.id,
            scan_config_id=candidate.scan_config_id,
            scan_config_name=scan_name,
            event_type_id=candidate.event_type_id,
            event_type_name=event_type_name,
            event_name=candidate.event_name,
            observed_count=candidate.observed_count,
            first_seen_at=candidate.first_seen_at,
            last_seen_at=candidate.last_seen_at,
            status=candidate.status,
            accepted_event_id=candidate.accepted_event_id,
            # Users are never deleted, so an empty ``resolved_by`` on an
            # accepted row is only ever the collector's resolver.
            auto_resolved=(
                candidate.status == SHADOW_STATUS_ACCEPTED and candidate.resolved_by is None
            ),
            sample_properties=candidate.sample_properties or [],
        )
        for candidate, scan_name, event_type_name in rows
    ]
    return ShadowEventListResponse(items=items, total=int(total), new_count=int(new_count))


async def _get_candidate(
    session: AsyncSession,
    project_id: uuid.UUID,
    candidate_id: uuid.UUID,
) -> ShadowEventCandidate:
    candidate = await session.scalar(
        select(ShadowEventCandidate).where(
            ShadowEventCandidate.id == candidate_id,
            ShadowEventCandidate.project_id == project_id,
        )
    )
    if candidate is None:
        raise HTTPException(status_code=404, detail="Shadow event candidate not found")
    return candidate


async def _event_type_on_branch(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    event_type_id: uuid.UUID,
) -> uuid.UUID:
    """Map ``event_type_id`` to its same-named counterpart on ``branch_id``.

    An id already on ``branch_id`` is returned unchanged.
    ``uq_event_type_project_name`` allows at most one counterpart. Raises 422 when
    there is none: a branch event must not use another branch's event type id.
    """
    row = await session.execute(
        select(EventType.branch_id, EventType.name).where(
            EventType.id == event_type_id, EventType.project_id == project_id
        )
    )
    found = row.first()
    if found is None:
        raise HTTPException(status_code=404, detail="Event type not found")
    detected_branch_id, name = found
    if detected_branch_id == branch_id:
        return event_type_id
    counterpart = await session.scalar(
        select(EventType.id).where(
            EventType.project_id == project_id,
            EventType.branch_id == branch_id,
            EventType.name == name,
        )
    )
    if counterpart is None:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Event type '{name}' does not exist on this branch. The scan detected "
                "this candidate against the main plan; accept it on main, or name an "
                "event type that exists on this branch."
            ),
        )
    return counterpart


# Inbox resolutions return audit metadata to the router instead of calling
# ``audit_service.record`` here: workers import from ``services`` but never
# from ``api``, keeping scan code unable to write audit rows (checked by
# ``tests/test_audit.py``).


@dataclass(frozen=True)
class ShadowEventAcceptResult:
    """Accept response plus audit metadata for the router.

    ``event_create`` is the exact input of ``event_service.create_event``, so the
    ``event.create`` audit payload matches ``POST /events``. ``event`` is the created
    event, or the existing one the candidate was linked to.
    """

    response: ShadowEventAcceptResponse
    event: Event
    #: ``None`` when the accept LINKED the candidate to an event that already held
    #: its identity: nothing was created, so there is no ``event.create`` to file.
    event_create: EventCreate | None
    candidate: ShadowEventCandidate


@dataclass(frozen=True)
class ShadowEventDismissResult:
    """Dismiss response plus the retired candidate row for the router's audit log."""

    response: ShadowEventDismissResponse
    candidate: ShadowEventCandidate


async def accept_shadow_event(
    session: AsyncSession,
    slug: str,
    candidate_id: uuid.UUID,
    data: ShadowEventAcceptRequest,
    *,
    user_id: uuid.UUID,
    branch_id: uuid.UUID | None,
) -> ShadowEventAcceptResult:
    project_id = await resolve_project_id(session, slug)
    candidate = await _get_candidate(session, project_id, candidate_id)
    if candidate.status != SHADOW_STATUS_NEW:
        raise HTTPException(
            status_code=409,
            detail=f"Candidate already {candidate.status}",
        )

    event_type_id = data.event_type_id or candidate.event_type_id
    if event_type_id is None:
        raise HTTPException(
            status_code=422,
            detail="event_type_id is required: the candidate has no detected event type",
        )

    resolved_branch_id = await resolve_branch_id(session, project_id, branch_id)
    if data.event_type_id is None:
        # Scan-detected ``event_type_id`` points to main; translate by name onto
        # ``resolved_branch_id`` before ``create_event`` validates branch scope.
        # A caller-provided id is passed unchanged: ``create_event`` refuses another branch's.
        event_type_id = await _event_type_on_branch(
            session,
            project_id=project_id,
            branch_id=resolved_branch_id,
            event_type_id=event_type_id,
        )
    main_branch_id = await resolve_branch_id(session, project_id, None)
    # Per event type, like every other statement of the identity rule
    # (``uq_event_scan_identity``, ``_guard_scan_identities``): a type-A event
    # holding identity X does not stop a type-B event from taking it.
    existing = await _identity_holder(
        session,
        project_id=project_id,
        branch_id=resolved_branch_id,
        event_type_id=event_type_id,
        identity=candidate.event_name,
    )
    if resolved_branch_id != main_branch_id:
        # On a working branch, link only against a main-branch holder because
        # the collector matches traffic against main. Linking a branch-only row
        # would mark the candidate accepted while main traffic stayed unmapped;
        # raise 409 so the operator merges first. Match main using the
        # scan-detected ``candidate.event_type_id``.
        main_holder = await _identity_holder(
            session,
            project_id=project_id,
            branch_id=main_branch_id,
            event_type_id=candidate.event_type_id,
            identity=candidate.event_name,
        )
        if main_holder is None and existing is not None and existing.status != EventStatus.archived:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Only this branch has an event with this identity. Merge the "
                    "branch; the next metrics collection then links this candidate "
                    "to it."
                ),
            )
        if main_holder is not None:
            existing = main_holder
    if existing is not None and existing.status == EventStatus.archived:
        raise HTTPException(
            status_code=409,
            detail="An archived event already has this source identity; restore it instead",
        )
    if existing is not None:
        # The identity was taken after the candidate was collected — a catalog
        # sync auto-created the event, or someone added it. The candidate IS
        # that event's traffic, so accepting it links the two instead of
        # refusing a duplicate nobody could otherwise clear. Nothing is created.
        await _resolve_candidate(
            session,
            candidate,
            status=SHADOW_STATUS_ACCEPTED,
            user_id=user_id,
            accepted_event_id=existing.id,
        )
        await session.commit()
        return ShadowEventAcceptResult(
            response=ShadowEventAcceptResponse(
                candidate_id=candidate.id,
                event_id=existing.id,
                status=SHADOW_STATUS_ACCEPTED,
                linked=True,
            ),
            event=existing,
            event_create=None,
            candidate=candidate,
        )

    event_create = EventCreate(
        event_type_id=event_type_id,
        name=data.name or candidate.event_name,
        status="live",
    )
    # Claimed BEFORE the event is created, in the transaction ``create_event``
    # commits: a concurrent accept or dismiss that also read ``new`` waits on
    # the row and then finds it resolved, instead of the two of them leaving an
    # event behind a dismissed candidate. A create that fails rolls the claim
    # back with it.
    await _resolve_candidate(session, candidate, status=SHADOW_STATUS_ACCEPTED, user_id=user_id)
    # Pass ``scan_identity`` into ``create_event`` so the metrics collector
    # matches this event, search indexes it in the same transaction, and
    # ``event_name_format`` does not 422 on missing field values (candidates
    # have none). Pass ``user_id`` so the event's created history names the editor.
    identity = candidate.event_name
    try:
        event = await event_service.create_event(
            session,
            slug,
            event_create,
            branch_id=branch_id,
            scan_identity=identity,
            user_id=user_id,
        )
    except Exception:
        # The rollback undoes the claim along with the event. The UPDATE after
        # it covers a claim something inside the create committed early: a
        # failed accept must leave the candidate ``new``, or it would read as
        # accepted with no event behind it and never be offered again.
        await session.rollback()
        await session.execute(
            update(ShadowEventCandidate)
            .where(
                ShadowEventCandidate.id == candidate_id,
                ShadowEventCandidate.status == SHADOW_STATUS_ACCEPTED,
                ShadowEventCandidate.accepted_event_id.is_(None),
                ShadowEventCandidate.resolved_by == user_id,
            )
            .values(status=SHADOW_STATUS_NEW, resolved_by=None, resolved_at=None)
        )
        await session.commit()
        raise

    candidate.accepted_event_id = event.id
    await session.commit()

    return ShadowEventAcceptResult(
        response=ShadowEventAcceptResponse(
            candidate_id=candidate.id,
            event_id=event.id,
            status=SHADOW_STATUS_ACCEPTED,
        ),
        event=event,
        event_create=event_create,
        candidate=candidate,
    )


async def _identity_holder(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    event_type_id: uuid.UUID | None,
    identity: str,
) -> Event | None:
    """The event on ``branch_id`` holding ``identity``, archived ones included.

    ``event_type_id=None`` (a candidate the collector resolved no type for)
    matches project-wide, as ``shadow_identity`` holds such candidates.
    """
    query = select(Event).where(
        Event.project_id == project_id,
        Event.branch_id == branch_id,
        # ``source_name``, or the name an authored event adopts as its
        # identity — the rule ``shadow_identity`` holds candidates by.
        scan_identity_column() == identity,
    )
    if event_type_id is not None:
        query = query.where(Event.event_type_id == event_type_id)
    # An event carrying the identity outright wins over one that adopts it.
    return await session.scalar(
        query.order_by(
            Event.source_name.is_distinct_from(identity), Event.created_at, Event.id
        ).limit(1)
    )


async def _resolve_candidate(
    session: AsyncSession,
    candidate: ShadowEventCandidate,
    *,
    status: str,
    user_id: uuid.UUID,
    accepted_event_id: uuid.UUID | None = None,
) -> None:
    """Atomically transition ``candidate`` from ``new`` to ``status``; 409 if lost.

    Re-checks ``status == new`` under the UPDATE row lock because the caller's
    initial status read is unlocked and can race with another request or the
    collector's resolver.
    """
    claimed = await session.execute(
        update(ShadowEventCandidate)
        .where(
            ShadowEventCandidate.id == candidate.id,
            ShadowEventCandidate.status == SHADOW_STATUS_NEW,
        )
        .values(
            status=status,
            accepted_event_id=accepted_event_id,
            resolved_by=user_id,
            resolved_at=datetime.now(UTC),
        )
    )
    if not getattr(claimed, "rowcount", 0):
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Candidate was resolved by another request",
        )


async def dismiss_shadow_event(
    session: AsyncSession,
    slug: str,
    candidate_id: uuid.UUID,
    *,
    user_id: uuid.UUID,
) -> ShadowEventDismissResult:
    project_id = await resolve_project_id(session, slug)
    candidate = await _get_candidate(session, project_id, candidate_id)
    if candidate.status != SHADOW_STATUS_NEW:
        raise HTTPException(
            status_code=409,
            detail=f"Candidate already {candidate.status}",
        )

    await _resolve_candidate(session, candidate, status=SHADOW_STATUS_DISMISSED, user_id=user_id)
    await session.commit()

    return ShadowEventDismissResult(
        response=ShadowEventDismissResponse(
            candidate_id=candidate.id,
            status=SHADOW_STATUS_DISMISSED,
        ),
        candidate=candidate,
    )


async def batch_shadow_events(
    session: AsyncSession,
    slug: str,
    data: ShadowEventBatchRequest,
    *,
    user_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    on_accepted: Callable[[ShadowEventAcceptResult], Awaitable[None]],
    on_dismissed: Callable[[ShadowEventDismissResult], Awaitable[None]],
) -> list[ShadowEventBatchItemResult]:
    """Accept or dismiss inbox rows independently, committing each row on its own.

    One refused item rolls back only itself and is returned alongside successes.
    Invokes ``on_accepted`` / ``on_dismissed`` right after each commit (not at
    the end) because a later item's rollback expires previously loaded ORM rows.
    """
    results: list[ShadowEventBatchItemResult] = []
    for item in data.items:
        try:
            if data.action == "accept":
                accepted = await accept_shadow_event(
                    session,
                    slug,
                    item.candidate_id,
                    ShadowEventAcceptRequest(event_type_id=item.event_type_id, name=item.name),
                    user_id=user_id,
                    branch_id=branch_id,
                )
                results.append(
                    ShadowEventBatchItemResult(
                        candidate_id=item.candidate_id,
                        ok=True,
                        status=accepted.response.status,
                        event_id=accepted.response.event_id,
                        linked=accepted.response.linked,
                    )
                )
                await on_accepted(accepted)
            else:
                dismissed = await dismiss_shadow_event(
                    session, slug, item.candidate_id, user_id=user_id
                )
                results.append(
                    ShadowEventBatchItemResult(
                        candidate_id=item.candidate_id,
                        ok=True,
                        status=dismissed.response.status,
                    )
                )
                await on_dismissed(dismissed)
        except HTTPException as exc:
            # Whatever the refused row had staged goes; the rows before it
            # committed on their own.
            await session.rollback()
            results.append(
                ShadowEventBatchItemResult(
                    candidate_id=item.candidate_id,
                    ok=False,
                    error=str(exc.detail),
                    error_status=exc.status_code,
                )
            )
    return results


async def list_dead_events(
    session: AsyncSession,
    slug: str,
    *,
    days: int = DEFAULT_DEAD_EVENT_DAYS,
) -> DeadEventListResponse:
    project_id = await resolve_project_id(session, slug)
    main_branch_id = await resolve_branch_id(session, project_id, None)
    cutoff = datetime.now(UTC) - timedelta(days=days)

    rows = (
        await session.execute(
            select(Event, func.coalesce(EventType.display_name, EventType.name))
            .join(EventType, EventType.id == Event.event_type_id)
            .where(
                Event.project_id == project_id,
                Event.branch_id == main_branch_id,
                dead_event_clause(cutoff),
            )
            .order_by(Event.last_seen_at.asc().nulls_first(), Event.name)
        )
    ).all()

    items = [
        DeadEventItem(
            event_id=event.id,
            name=event.name,
            event_type_id=event.event_type_id,
            event_type_name=event_type_name,
            last_seen_at=event.last_seen_at,
            created_at=event.created_at,
        )
        for event, event_type_name in rows
    ]
    return DeadEventListResponse(items=items, total=len(items), days=days)


async def archive_dead_events(
    session: AsyncSession,
    slug: str,
    data: DeadEventArchiveRequest,
    *,
    user_id: uuid.UUID,
    branch_id: uuid.UUID | None,
) -> DeadEventArchiveResponse:
    """Bulk-retire dead events to ``deprecated`` or ``archived``.

    Delegates to ``event_service.bulk_update_events``, which returns 404 if any id
    is not on the branch. Change history, the update and the search reindex commit
    in one transaction. On main, the project cache is cleared after that commit.
    """
    # Dedup while preserving order so a repeated id is counted (and echoed) once.
    unique_ids = list(dict.fromkeys(data.event_ids))
    await event_service.bulk_update_events(
        session,
        slug,
        EventBulkUpdate(event_ids=unique_ids, status=data.status),
        branch_id=branch_id,
        user_id=user_id,
    )
    return DeadEventArchiveResponse(
        event_ids=unique_ids,
        status=data.status,
        archived_count=len(unique_ids),
    )


async def get_coverage(
    session: AsyncSession,
    slug: str,
    *,
    days: int = DEFAULT_COVERAGE_DAYS,
    scan_config_id: uuid.UUID | None = None,
) -> CoverageResponse:
    project_id = await resolve_project_id(session, slug)
    time_from = datetime.now(UTC) - timedelta(days=days)

    query = (
        select(
            CoverageMetric.bucket,
            func.sum(CoverageMetric.total_count),
            func.sum(CoverageMetric.matched_count),
        )
        .join(ScanConfig, ScanConfig.id == CoverageMetric.scan_config_id)
        .where(
            ScanConfig.project_id == project_id,
            CoverageMetric.bucket >= time_from,
        )
        .group_by(CoverageMetric.bucket)
        .order_by(CoverageMetric.bucket)
    )
    if scan_config_id is not None:
        query = query.where(CoverageMetric.scan_config_id == scan_config_id)

    rows = (await session.execute(query)).all()
    items = [
        CoverageBucket(
            bucket=bucket,
            total_count=int(total or 0),
            matched_count=int(matched or 0),
        )
        for bucket, total, matched in rows
    ]
    total_sum = sum(item.total_count for item in items)
    matched_sum = sum(item.matched_count for item in items)
    coverage_pct = (matched_sum / total_sum * 100) if total_sum else 0.0
    return CoverageResponse(
        items=items,
        summary=CoverageSummary(
            total_count=total_sum,
            matched_count=matched_sum,
            coverage_pct=round(coverage_pct, 2),
        ),
        days=days,
    )
