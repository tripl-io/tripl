from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tripl.models.implementation_ticket import ImplementationTicket
from tripl.models.project_tracker_config import ProjectTrackerConfig
from tripl.outbound import http, trackers
from tripl.schemas.implementation_ticket import ImplementationTicketResponse
from tripl.services.events.event_service import get_event
from tripl.services.orgs.org_tracker_defaults_service import (
    NO_DEFAULTS,
    OrgTrackerDefaults,
    defaults_for_project_sync,
    resolve_jira_config,
    resolve_linear_config,
)
from tripl.services.plan.branch_counterparts import main_counterparts
from tripl.services.plan.plan_branch_lookup import resolve_branch_id
from tripl.services.projects.project_lookup import resolve_project_id

logger = logging.getLogger(__name__)

# ``ProjectTrackerConfig.tracker_type`` / ``ImplementationTicket.tracker_type``.
TRACKER_JIRA = "jira"
TRACKER_LINEAR = "linear"


async def list_branch_tickets(
    session: AsyncSession,
    slug: str,
    branch_id: uuid.UUID,
) -> list[ImplementationTicketResponse]:
    """Return tracker tickets opened for one branch, oldest first.

    Verifies branch ownership in the resolved project through
    :func:`plan_branch_lookup.resolve_branch_id`.
    """
    project_id = await resolve_project_id(session, slug)
    resolved_branch_id = await resolve_branch_id(session, project_id, branch_id)
    rows = (
        (
            await session.execute(
                select(ImplementationTicket)
                .where(ImplementationTicket.branch_id == resolved_branch_id)
                .order_by(ImplementationTicket.created_at)
            )
        )
        .scalars()
        .all()
    )
    return [ImplementationTicketResponse.model_validate(row) for row in rows]


async def list_event_tickets(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    branch_id: uuid.UUID | None = None,
) -> list[ImplementationTicketResponse]:
    """Return all tracker tickets referencing ``event_id``, oldest first.

    Scopes via :func:`event_service.get_event` (404 across projects) and resolves
    branch copies to main twins because ``event_ids`` stores main ids. Filters
    JSON ``event_ids`` in Python for dialect portability.
    """
    event = await get_event(session, slug, event_id, branch_id, strict_branch=False)
    project_id = event.project_id
    twins = await main_counterparts(session, project_id=project_id, events=[event])
    target_id = str(twins.get(event.id, event).id)
    rows = (
        (
            await session.execute(
                select(ImplementationTicket)
                .where(ImplementationTicket.project_id == project_id)
                .order_by(ImplementationTicket.created_at)
            )
        )
        .scalars()
        .all()
    )
    return [
        ImplementationTicketResponse.model_validate(row)
        for row in rows
        if target_id in (row.event_ids or [])
    ]


@dataclass(frozen=True)
class _TicketRef:
    """The ticket columns a comment needs, read while a session is at hand.

    The HTTP half runs without one (in a thread, for the async caller), where a
    lazy load of an expired ORM attribute would raise instead of loading.
    """

    id: uuid.UUID
    tracker_type: str
    external_id: str | None
    external_key: str | None


def _ticket_ref(ticket: ImplementationTicket) -> _TicketRef:
    return _TicketRef(
        id=ticket.id,
        tracker_type=ticket.tracker_type or TRACKER_JIRA,
        external_id=ticket.external_id,
        external_key=ticket.external_key,
    )


def _load_comment_inputs(
    session: Session, ticket: ImplementationTicket
) -> tuple[ProjectTrackerConfig | None, _TicketRef, OrgTrackerDefaults]:
    config = session.scalar(
        select(ProjectTrackerConfig).where(ProjectTrackerConfig.project_id == ticket.project_id)
    )
    # Organization-level tracker defaults used as fallback under project settings.
    defaults = defaults_for_project_sync(session, ticket.project_id)
    # Freshly loaded, so every column the HTTP half reads is already populated
    # and nothing it touches can trigger a lazy load.
    return config, _ticket_ref(ticket), defaults


def _post_ticket_comment(
    config: ProjectTrackerConfig | None,
    ticket: _TicketRef,
    text: str,
    defaults: OrgTrackerDefaults = NO_DEFAULTS,
) -> bool:
    """Post a tracker comment without a DB session. Never raises.

    Only posts when the project's active tracker matches ``ticket.tracker_type``
    so credentials for one vendor are never sent to another.
    """
    try:
        if config is None or not config.enabled:
            return False
        if ticket.tracker_type != (config.tracker_type or TRACKER_JIRA):
            return False
        if not text.strip():
            return False

        if ticket.tracker_type == TRACKER_LINEAR:
            linear = resolve_linear_config(config, defaults)
            issue_ref = ticket.external_id or ticket.external_key
            if linear is None or not issue_ref:
                return False
            api_key, _team_id = linear
            return trackers.add_linear_comment(api_key=api_key, issue_id=issue_ref, body=text)

        jira = resolve_jira_config(config, defaults)
        if jira is None or not ticket.external_key:
            return False
        base_url, auth_email, api_token, _project_key, _issue_type = jira
        # DNS-rebinding defense, as on every other outbound Jira call.
        http.reject_private_target(base_url, field="Jira base_url")
        return trackers.add_jira_comment(
            base_url=base_url,
            auth_email=auth_email,
            api_token=api_token,
            issue_key=ticket.external_key,
            body_text=text,
        )
    except Exception:
        # A comment is a courtesy. Whatever triggered it (the scan's auto-live
        # transition) already happened and must not be undone by a tracker
        # outage, so the failure is logged — without the credential; the
        # transport's errors carry scheme and host only — and swallowed.
        logger.warning(
            "Could not comment on %s ticket %s", ticket.tracker_type, ticket.id, exc_info=True
        )
        return False


async def add_ticket_comment_async(
    session: AsyncSession, ticket: ImplementationTicket, text: str
) -> bool:
    """Post ``text`` on ``ticket`` in Jira or Linear, returning True on success.

    Best effort: returns False and never raises on missing config or failure.
    Runs blocking HTTP (10s timeout) in a worker thread, so call after
    committing the transaction rather than while holding row locks.
    """
    try:
        config, ref, defaults = await session.run_sync(_load_comment_inputs, ticket)
    except Exception:
        logger.warning("Could not load tracker config for ticket comment", exc_info=True)
        return False
    return await asyncio.to_thread(_post_ticket_comment, config, ref, text, defaults)
