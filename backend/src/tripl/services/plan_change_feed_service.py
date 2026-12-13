"""Plan change feed: queue a merge's changelog for the destinations that opted in.

Called once per merge, after the merge is committed. Alert rules are not
involved: a destination receives plan changes only when
``alert_destinations.plan_changes_enabled`` is set, and only Slack and webhook
destinations can set it.

One ``plan_change_deliveries`` row per (merge revision, destination) is the
idempotency key. Inserting is ``ON CONFLICT DO NOTHING``, so running this twice
for the same merge queues nothing the second time, and only rows this call
actually inserted are dispatched.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.plan_change_delivery import PlanChangeDelivery
from tripl.models.project import Project
from tripl.models.user import User
from tripl.services._celery_dispatch import dispatch
from tripl.services.plan_changelog import build_changelog
from tripl.services.plan_revision_service import compute_plan_diff_entries

logger = logging.getLogger(__name__)

PLAN_CHANGE_TYPES = (AlertDestinationType.slack.value, AlertDestinationType.webhook.value)


def _display_name(user: User | None) -> str | None:
    """A name for the message. Never the email: it would leave the app."""
    return (user.name or None) if user is not None else None


async def enqueue_merge_changelog(
    bind: Any,
    *,
    project_id: uuid.UUID,
    revision_id: uuid.UUID,
    branch_id: uuid.UUID,
    branch_name: str,
    author_id: uuid.UUID | None,
    actor_id: uuid.UUID | None,
    before_payload: dict[str, Any],
    after_payload: dict[str, Any],
) -> int:
    """Queue the changelog of one merge. Returns how many deliveries were dispatched.

    ``before_payload`` is main just before the merge and ``after_payload`` main
    just after, so the diff is exactly what main gained, renames and
    deprecations included. Opens its own session; the caller's stays untouched.
    """
    async with AsyncSession(bind, expire_on_commit=False) as session:
        project = await session.get(Project, project_id)
        if project is None or project.is_demo:
            return 0
        destinations = (
            await session.scalars(
                select(AlertDestination.id).where(
                    AlertDestination.project_id == project_id,
                    AlertDestination.enabled.is_(True),
                    AlertDestination.plan_changes_enabled.is_(True),
                    AlertDestination.type.in_(PLAN_CHANGE_TYPES),
                )
            )
        ).all()
        if not destinations:
            return 0
        entries = compute_plan_diff_entries(before_payload, after_payload, origins_complete=True)
        items, summary, housekeeping_count = build_changelog(entries)
        if not items:
            return 0
        author = await session.get(User, author_id) if author_id is not None else None
        actor = await session.get(User, actor_id) if actor_id is not None else None
        changelog: dict[str, Any] = {
            "items": [item.model_dump(mode="json") for item in items],
            "summary": summary,
            "housekeeping_count": housekeeping_count,
            "branch_id": str(branch_id),
            "branch_name": branch_name,
            "author": _display_name(author),
            "merged_by": _display_name(actor),
        }
        rows = [
            {
                "id": uuid.uuid4(),
                "project_id": project_id,
                "revision_id": revision_id,
                "destination_id": destination_id,
                "changelog": changelog,
            }
            for destination_id in destinations
        ]
        dialect = session.get_bind().dialect.name
        insert = (postgresql if dialect == "postgresql" else sqlite).insert
        statement = (
            insert(PlanChangeDelivery)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["revision_id", "destination_id"])
            .returning(PlanChangeDelivery.id)
        )
        new_ids = list((await session.scalars(statement)).all())
        await session.commit()

    if not new_ids:
        return 0
    # Imported here: the task module pulls in the whole outbound-channel stack.
    from tripl.worker.tasks.plan_change_feed import send_plan_change_delivery

    dispatched = 0
    for delivery_id in new_ids:
        try:
            await dispatch(send_plan_change_delivery.delay, str(delivery_id))
            dispatched += 1
        except Exception:  # noqa: BLE001 — the row stays pending; the merge is committed
            logger.exception("Failed to dispatch plan change delivery %s", delivery_id)
    return dispatched
