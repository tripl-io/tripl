import uuid

from fastapi import APIRouter

from tripl.api.deps import BranchIdDep, SessionDep
from tripl.schemas.implementation_ticket import ImplementationTicketResponse
from tripl.services.plan import implementation_ticket_service

router = APIRouter(
    prefix="/projects/{slug}/branches/{branch_id}/implementation-tickets",
    tags=["implementation-tickets"],
)


@router.get("", response_model=list[ImplementationTicketResponse])
async def list_branch_implementation_tickets(
    session: SessionDep, slug: str, branch_id: uuid.UUID
) -> list[ImplementationTicketResponse]:
    """List implementation tickets opened for a plan branch (read-only).

    Available to any project member. Tickets are created automatically when a
    branch merges, never directly by clients.
    """
    return await implementation_ticket_service.list_branch_tickets(session, slug, branch_id)


# A second router in the same module: the whole ticket READ surface stays in
# one file, and the auth note above serves both — neither route mutates, so
# neither carries an editor gate.
event_router = APIRouter(
    prefix="/projects/{slug}/events/{event_id}/implementation-tickets",
    tags=["implementation-tickets"],
)


@event_router.get("", response_model=list[ImplementationTicketResponse])
async def list_event_implementation_tickets(
    session: SessionDep,
    slug: str,
    event_id: uuid.UUID,
    branch_id: BranchIdDep,
) -> list[ImplementationTicketResponse]:
    """List implementation tickets that referenced this event across merged branches.

    Read-only history (populated when an issue-tracker integration is enabled
    and branches merge); does not replace editable meta fields.
    """
    return await implementation_ticket_service.list_event_tickets(
        session, slug, event_id, branch_id
    )
