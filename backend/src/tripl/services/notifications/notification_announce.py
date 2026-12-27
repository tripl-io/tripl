"""Shared request-path notification helpers for comment, event, and branch writes.

:func:`best_effort` runs auto-subscribe or ``notify`` inside a savepoint so a
notification failure rolls back only itself and never fails the caller's write.
:func:`announce_mentions` runs the shared ``@mention`` pass, ignoring mutes and
returning the notified user ids so later passes can exclude them.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.user import User
from tripl.services.notifications import notification_service
from tripl.services.notifications.mentions import mentioned_user_ids

logger = logging.getLogger(__name__)


async def best_effort(
    session: AsyncSession, what: str, step: Callable[[], Awaitable[object]]
) -> None:
    """Run ``step`` in a savepoint; on any failure roll it back, log, and carry on."""
    try:
        async with session.begin_nested():
            await step()
    except Exception:  # a notification must never fail the write
        logger.exception("Notification step %r failed; the write stands", what)


async def actor_label(session: AsyncSession, actor_id: uuid.UUID | None) -> str:
    """How a notification title names whoever acted."""
    actor = await session.get(User, actor_id) if actor_id is not None else None
    return (actor.name or actor.email) if actor is not None else "Someone"


async def announce_mentions(
    session: AsyncSession,
    *,
    body: str,
    title: str,
    common: notification_service.NotifyCommon,
) -> set[uuid.UUID]:
    """The ``mention`` pass: every @mentioned member, subscribed or not, mute ignored.

    Answers who was reached, for the caller's later passes to exclude.
    """
    user_ids = mentioned_user_ids(body)
    if not user_ids:
        return set()
    return await notification_service.notify(
        session,
        kind="mention",
        title=title,
        user_ids=user_ids,
        honour_mute=False,
        **common,
    )


__all__ = ["actor_label", "announce_mentions", "best_effort"]
