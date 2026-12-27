"""Threaded event discussions stored outside plan content.

Uses ``event_photo_comments`` with ``photo_id=None`` and ``event_id`` set, so
discussions stay out of ``build_plan_snapshot``, branch deep-copies, approval
hashes, and the search index (which select on ``photo_id``). On branch merge,
``plan_branch_merge_service._hand_over_event_discussions`` moves
branch-anchored threads onto the main row.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import NamedTuple

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from tripl.models.event import Event
from tripl.models.event_photo_comment import (
    EVENT_COMMENT_STATUS_OPEN,
    EVENT_COMMENT_STATUS_RESOLVED,
    EVENT_COMMENT_STATUS_SNOOZED,
    EventPhotoComment,
)
from tripl.models.event_type import EventType
from tripl.models.user import User
from tripl.schemas.event_photo import EventCommentActionRequest
from tripl.services.events.event_photo_service import ensure_comment_deletable
from tripl.services.events.shadow_identity import scan_identity_column
from tripl.services.notifications import (
    notification_announce,
    notification_service,
    subscription_service,
)
from tripl.services.notifications.mentions import excerpt
from tripl.services.plan.branch_counterparts import has_live_origin, main_counterparts
from tripl.services.plan.plan_branch_locks import hold_branch_for_plan_write
from tripl.services.projects.project_links import project_link
from tripl.services.projects.project_lookup import resolve_project_id


class EventThread(NamedTuple):
    """Where an event's discussion is written, and every row it is read from."""

    # The row a NEW thread is anchored on: the main twin of a branch copy, else
    # the event itself.
    home: Event
    # ``home`` plus the event's own row. The two differ only for a branch row
    # that has a twin, and that row can still hold a thread of its own — one
    # started before main had the event.
    anchors: frozenset[uuid.UUID]


async def event_thread(session: AsyncSession, slug: str, event_id: uuid.UUID) -> EventThread:
    """Resolve the write anchor (``home``) and read ``anchors`` for an event.

    New threads write to the main twin if one exists (else ``event``) so branch copies
    share main's discussion. Branch copies read both rows for pre-twin threads. Main rows
    read only their own anchor: the merge moves a branch's threads there.
    """
    project_id = await resolve_project_id(session, slug)
    event = (
        await session.execute(
            select(Event).where(Event.id == event_id, Event.project_id == project_id)
        )
    ).scalar_one_or_none()
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    twins = await main_counterparts(session, project_id=project_id, events=[event])
    home = twins.get(event.id, event)
    return EventThread(home=home, anchors=frozenset({home.id, event.id}))


async def list_comments(
    session: AsyncSession, slug: str, event_id: uuid.UUID
) -> list[EventPhotoComment]:
    thread = await event_thread(session, slug, event_id)
    rows = await session.execute(
        select(EventPhotoComment)
        .where(EventPhotoComment.event_id.in_(list(thread.anchors)))
        .order_by(EventPhotoComment.created_at.asc())
    )
    return list(rows.scalars().all())


async def _wait_out_a_merge_of_the_events_branch(
    session: AsyncSession, slug: str, event_id: uuid.UUID
) -> None:
    """Lock the event's working branch row ``FOR SHARE`` before resolving anchors.

    Merges hold that row ``FOR UPDATE`` while moving branch threads to main, so
    waiting keeps replies on their parent's post-merge anchor. Skips main rows,
    allows merged or closed branches, and leaves missing events to 404.
    """
    project_id = await resolve_project_id(session, slug)
    branch_id = await session.scalar(
        select(Event.branch_id).where(Event.id == event_id, Event.project_id == project_id)
    )
    if branch_id is not None:
        await hold_branch_for_plan_write(session, branch_id, working_only=True)


async def create_comment(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    *,
    body: str,
    parent_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
) -> EventPhotoComment:
    await _wait_out_a_merge_of_the_events_branch(session, slug, event_id)
    thread = await event_thread(session, slug, event_id)
    anchor_id = thread.home.id
    if parent_id is not None:
        parent = await session.get(EventPhotoComment, parent_id)
        if parent is None or parent.event_id is None or parent.event_id not in thread.anchors:
            raise HTTPException(status_code=400, detail="parent_id must belong to this event")
        # Anchor replies on ``parent.event_id`` so each thread stays on one row.
        # Branch merge, ``_merge_event_into_group``, and branch-row deletes move
        # or drop threads by anchor; the branch lock above ensures ``parent``
        # reflects any concurrent merge.
        anchor_id = parent.event_id

    comment = EventPhotoComment(
        event_id=anchor_id,
        photo_id=None,
        parent_id=parent_id,
        user_id=user_id,
        body=body.strip(),
    )
    session.add(comment)
    await session.flush()
    # Best-effort, each step in a savepoint of the comment's transaction: the
    # subscription and the notifications land with the comment, and a failure
    # in either is logged and rolled back alone — it never fails the comment.
    await _announce_comment(session, slug, event_id, thread, comment)
    await session.commit()
    await session.refresh(comment)
    return comment


async def _announce_comment(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    thread: EventThread,
    comment: EventPhotoComment,
) -> None:
    """Subscribe the commenter and notify, each pass skipping people already reached.

    ``mention`` ignores mute. ``open_question`` is for new threads only and goes to
    event authors and owners and type owners. ``comment`` or ``reply`` goes to
    event watchers: watching an event type does not bring its events' comments.
    Subscriptions are read from every anchor. New subscriptions, notifications and
    the mute check use ``home.id``.
    """
    home = thread.home
    actor_id = comment.user_id

    async def subscribe_commenter() -> None:
        await subscription_service.subscribe(
            session,
            user_id=actor_id,
            project_id=home.project_id,
            entity_type=subscription_service.EVENT,
            entity_id=home.id,
            reason="commenter",
        )

    async def notify_watchers() -> None:
        who = await notification_announce.actor_label(session, actor_id)
        event_label = home.name or home.title or "an event"
        common: notification_service.NotifyCommon = {
            "project_id": home.project_id,
            "entity_type": subscription_service.EVENT,
            "entity_id": home.id,
            "url": await project_link(session, home.project_id, f"/events/detail/{home.id}"),
            "body": excerpt(comment.body),
            "actor_user_id": actor_id,
        }
        event_refs = [
            (subscription_service.EVENT, anchor) for anchor in {*thread.anchors, event_id}
        ]
        reached = await notification_announce.announce_mentions(
            session,
            body=comment.body,
            title=f"{who} mentioned you on {event_label}",
            common=common,
        )
        if comment.parent_id is None:
            reached |= await notification_service.notify(
                session,
                kind="open_question",
                title=f"{who} asked a question on {event_label}",
                watchers_of=[(subscription_service.EVENT_TYPE, home.event_type_id)],
                watcher_reasons=("owner",),
                user_ids=await subscription_service.subscriber_ids(
                    session, event_refs, reasons=("author", "owner")
                ),
                exclude_user_ids=reached,
                **common,
            )
        is_reply = comment.parent_id is not None
        await notification_service.notify(
            session,
            kind="reply" if is_reply else "comment",
            title=f"{who} {'replied' if is_reply else 'commented'} on {event_label}",
            watchers_of=event_refs,
            exclude_user_ids=reached,
            **common,
        )

    await notification_announce.best_effort(session, "subscribe commenter", subscribe_commenter)
    await notification_announce.best_effort(session, "event comment", notify_watchers)


async def delete_comment(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    comment_id: uuid.UUID,
    *,
    user: User,
) -> None:
    thread = await event_thread(session, slug, event_id)
    comment = await session.get(EventPhotoComment, comment_id)
    if comment is None or comment.event_id not in thread.anchors:
        raise HTTPException(status_code=404, detail="Comment not found")
    await ensure_comment_deletable(session, comment, user, thread.home.project_id)
    await session.delete(comment)
    await session.commit()


def unanswered_clause(now: datetime | None = None) -> ColumnElement[bool]:
    """Match top-level event threads that still need an answer.

    Treats lapsed snoozes as open at read time rather than relying on a sweeper.
    Excludes replies because resolution state belongs to the thread root.
    """
    moment = now or datetime.now(UTC)
    return and_(
        EventPhotoComment.event_id.is_not(None),
        EventPhotoComment.parent_id.is_(None),
        or_(
            EventPhotoComment.status == EVENT_COMMENT_STATUS_OPEN,
            and_(
                EventPhotoComment.status == EVENT_COMMENT_STATUS_SNOOZED,
                EventPhotoComment.snoozed_until <= moment,
            ),
        ),
    )


async def apply_comment_action(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    comment_id: uuid.UUID,
    data: EventCommentActionRequest,
    user_id: uuid.UUID | None,
) -> EventPhotoComment:
    """Resolve, snooze or reopen one thread.

    Refused on a reply (400): resolution belongs to the thread, and letting a
    reply carry its own would make "is this question answered" a question with
    several contradictory answers.
    """
    thread = await event_thread(session, slug, event_id)
    comment = await session.get(EventPhotoComment, comment_id)
    if comment is None or comment.event_id not in thread.anchors:
        raise HTTPException(status_code=404, detail="Comment not found")
    if comment.parent_id is not None:
        raise HTTPException(
            status_code=400,
            detail="Only a top-level comment carries resolution state",
        )

    now = datetime.now(UTC)
    if data.action == "resolve":
        comment.status = EVENT_COMMENT_STATUS_RESOLVED
        comment.resolved_at = now
        comment.resolved_by = user_id
        comment.snoozed_until = None
    elif data.action == "snooze":
        comment.status = EVENT_COMMENT_STATUS_SNOOZED
        comment.snoozed_until = data.snoozed_until
        comment.resolved_at = None
        comment.resolved_by = user_id
    else:
        comment.status = EVENT_COMMENT_STATUS_OPEN
        comment.resolved_at = None
        comment.resolved_by = None
        comment.snoozed_until = None

    # Check ``model_fields_set`` so an omitted ``note`` keeps the stored value
    # while an explicit null clears it. Reopening always clears the note.
    if data.action == "reopen":
        comment.resolution_note = None
    elif "note" in data.model_fields_set:
        comment.resolution_note = data.note

    await session.commit()
    await session.refresh(comment)
    return comment


async def events_with_open_questions(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    main_branch_id: uuid.UUID,
) -> set[uuid.UUID]:
    """Return event ids on ``branch_id`` whose discussion has an unanswered thread.

    Open threads are found by their anchor row. Threads anchored on main are then
    mapped to rows of ``branch_id``, because matching anchors against branch ids
    alone would miss every question held on the main twin.
    """
    anchors = set(
        (
            await session.execute(
                # Joined to events for the project scope, not filtered afterwards:
                # the comment table spans every project on the instance, and an
                # unscoped set would put another project's threads into this
                # project's IN list.
                select(EventPhotoComment.event_id)
                .join(Event, Event.id == EventPhotoComment.event_id)
                .where(Event.project_id == project_id, unanswered_clause())
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    if not anchors or branch_id == main_branch_id:
        # On main the anchor IS the row. A branch-only event also anchors its own
        # thread, which the union below keeps.
        return {anchor for anchor in anchors if anchor is not None}

    # Match main anchors only: another branch's thread on the same key is not
    # an anchor of this branch's row and would match it with a zero count.
    keys = (
        await session.execute(
            select(EventType.name, scan_identity_column())
            .select_from(Event)
            .join(EventType, EventType.id == Event.event_type_id)
            .where(Event.id.in_(anchors), Event.branch_id == main_branch_id)
        )
    ).all()
    if not keys:
        return {anchor for anchor in anchors if anchor is not None}
    # Match copies by ``origin_id`` and origin-less rows by key (mirroring
    # ``main_counterparts``); matching by key alone would include a namesake
    # copy whose thread count is zero.
    branch_ids = (
        (
            await session.execute(
                select(Event.id)
                .select_from(Event)
                .join(EventType, EventType.id == Event.event_type_id)
                .where(
                    Event.project_id == project_id,
                    Event.branch_id == branch_id,
                    or_(
                        Event.origin_id.in_(anchors),
                        and_(
                            ~has_live_origin(main_branch_id),
                            tuple_(EventType.name, scan_identity_column()).in_(
                                [tuple(k) for k in keys]
                            ),
                        ),
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    # Union with ``anchors`` so branch-only events and pre-twin threads are
    # included alongside twin threads (matching ``open_question_counts``).
    # Anchors on other branches cannot match rows filtered to ``branch_id``.
    return set(branch_ids) | {anchor for anchor in anchors if anchor is not None}


async def open_question_counts(
    session: AsyncSession, *, project_id: uuid.UUID, events: Sequence[Event]
) -> dict[uuid.UUID, int]:
    """Map each event id to its unanswered thread count across row and main twin.

    Counts over the same anchors ``event_thread`` and
    ``events_with_open_questions`` use so the filter and badge agree.
    """
    if not events:
        return {}
    twins = await main_counterparts(session, project_id=project_id, events=events)
    anchors_by_event = {ev.id: {ev.id, twins.get(ev.id, ev).id} for ev in events}
    rows = (
        await session.execute(
            select(EventPhotoComment.event_id, func.count(EventPhotoComment.id))
            .where(
                EventPhotoComment.event_id.in_(
                    {anchor for anchors in anchors_by_event.values() for anchor in anchors}
                ),
                unanswered_clause(),
            )
            .group_by(EventPhotoComment.event_id)
        )
    ).all()
    by_anchor = {anchor: count for anchor, count in rows}
    return {
        event_id: sum(by_anchor.get(anchor, 0) for anchor in anchors)
        for event_id, anchors in anchors_by_event.items()
    }
