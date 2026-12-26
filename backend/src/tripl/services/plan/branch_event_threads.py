"""Move branch event discussions onto their main twins before deleting branch rows.

A branch row holds its own thread when it had no main twin at the time of the comment.
Once a twin exists, ``event_comment_service.event_thread`` reads both anchors, but
deleting the branch row would still cascade-delete its half of the thread.

Every path that deletes branch events must call ``rescue_branch_event_threads`` first:
event delete, event type delete, branch delete, and ``delete_branch_entities`` (revert
and update from main). It uses the same ``move_event_threads`` as the merge.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping

from sqlalchemy import exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.id_chunks import chunked
from tripl.models.event import Event
from tripl.models.event_photo_comment import EventPhotoComment
from tripl.services.notifications import subscription_service
from tripl.services.plan.branch_counterparts import main_counterparts

__all__ = ["move_event_threads", "rescue_branch_event_threads"]


async def move_event_threads(
    session: AsyncSession, *, target_by_event_id: Mapping[uuid.UUID, uuid.UUID]
) -> None:
    """Move each event's own comments (``photo_id IS NULL``) and subscriptions to its target.

    Rows are updated in place, not copied, so ids and resolution state survive. One update
    moves whole threads only because ``event_comment_service.create_comment`` anchors a reply
    on its parent's event. Watchers whose subscription stayed would stop hearing about it.
    """
    await subscription_service.rekey_event_subscriptions(
        session, target_by_event_id=dict(target_by_event_id)
    )
    for event_id, target_id in target_by_event_id.items():
        await session.execute(
            update(EventPhotoComment)
            .where(
                EventPhotoComment.event_id == event_id,
                EventPhotoComment.photo_id.is_(None),
            )
            # Re-anchored, not edited: named explicitly so the column's onupdate
            # does not stamp the move time on every row that moved.
            .values(event_id=target_id, updated_at=EventPhotoComment.updated_at)
        )


async def rescue_branch_event_threads(
    session: AsyncSession, *, project_id: uuid.UUID, event_ids: Collection[uuid.UUID]
) -> None:
    """Move threads on doomed branch events to their current main twins before delete.

    Only branch rows that both hold comments and have a main twin move. Main rows
    are ignored by ``main_counterparts``, and branch rows without a twin lose
    their threads with the row. Work scales with commented rows, not total ids.
    """
    for chunk in chunked(list(event_ids)):
        anchored = (
            await session.scalars(
                select(Event).where(
                    Event.project_id == project_id,
                    Event.id.in_(chunk),
                    exists().where(
                        EventPhotoComment.event_id == Event.id,
                        EventPhotoComment.photo_id.is_(None),
                    ),
                )
            )
        ).all()
        if not anchored:
            continue
        twins = await main_counterparts(session, project_id=project_id, events=anchored)
        await move_event_threads(
            session,
            target_by_event_id={event_id: twin.id for event_id, twin in twins.items()},
        )
