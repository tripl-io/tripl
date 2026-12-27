"""Activity builder: event change history, Figma embed spec, and discussion threads.

Seeds the initial ``created`` ``EventChange`` for every authored event, a small
edit history (from which the audit builder derives ``event.update`` rows so both
surfaces agree), one external-URL Figma ``EventPhoto`` with no blob storage, and
event/spec comment threads.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.domain_enums import EventPhotoKind
from tripl.models.event import Event
from tripl.models.event_change import EventChange
from tripl.models.event_photo import EventPhoto
from tripl.models.event_photo_comment import EventPhotoComment
from tripl.worker.demo.context import DemoContext

_FIGMA_URL = "https://www.figma.com/file/DEMO0paywall/Paywall-Spec?node-id=0-1"

# (event name, days ago, ((field, old value, new value), ...)).
# Fields grouped in one entry represent one PATCH (one audit row, multiple
# EventChange rows). Restrict fields to ``event_service._TRACKED_FIELDS`` so
# history and derived audit payloads never contain untracked fields.
_EDITS: tuple[tuple[str, int, tuple[tuple[str, str | None, str | None], ...]], ...] = (
    # Home Screen View: reviewed, shipped, and renamed to the convention.
    ("Home Screen View", 5, (("status", "in_review", "live"),)),
    (
        "Home Screen View",
        3,
        (("description", "User opens the home screen.", "User lands on the home screen."),),
    ),
    ("Home Screen View", 1, (("name", "Home View", "Home Screen View"),)),
    # The two retirements the catalog asserts and nothing explained: without
    # these, an archived and a deprecated event sit there with no record of
    # anybody having decided either.
    ("Legacy CTA Click", 2, (("status", "live", "archived"),)),
    # Two fields in one request, which is how deprecation actually works: the
    # sunset date is what makes it actionable rather than a label. ``sunset_at``
    # is filled from the event itself below, so the history cannot disagree with
    # the date the catalog shows.
    ("Promo Applied", 4, (("status", "live", "deprecated"), ("sunset_at", None, None))),
)

# Read off the event rather than authored here, so the two cannot drift.
_DERIVED_FROM_EVENT = "sunset_at"


def _edit_instant(now: datetime, days_ago: int, created_at: datetime) -> datetime:
    """Return an edit timestamp clamped to at least one hour after ``created_at``."""
    return max(now - timedelta(days=days_ago), created_at + timedelta(hours=1))


# Event discussion threads: (event name, days ago, top-level body, replies).
# Written as the creator talking to their team: the demo has one real user.
_THREADS: tuple[tuple[str, int, str, tuple[str, ...]], ...] = (
    (
        "Purchase Completed",
        2,
        "Some purchases arrive with amount 0.00. Are these store-side test "
        "transactions, or are we dropping the price on the client?",
        ("Seen on 6.20 builds only so far. Tagging Payments to check the receipt parser.",),
    ),
    (
        "Trial Started",
        4,
        "The warehouse shows prod_weekly on trials, which the plan does not list. "
        "Is the weekly plan an experiment we forgot to document?",
        (),
    ),
    (
        "Recipe Rated",
        6,
        "Web added recipe_rated for the same moment, ready for dev. One of the two "
        "has to go before the web build ships.",
        (),
    ),
)
_FIGMA_COMMENT = (
    "The plan picker moved above the fold in this frame; Paywall View should keep "
    "firing once per screen open, not on every scroll."
)


async def build_activity(session: AsyncSession, ctx: DemoContext) -> None:
    await _build_creation_history(session, ctx)
    await _build_event_history(session, ctx)
    photo = await _build_figma_spec(session, ctx)
    await _build_discussion(session, ctx, photo)


async def _build_creation_history(session: AsyncSession, ctx: DemoContext) -> None:
    """Insert ``EventChange(field="created")`` for every authored event.

    Matches ``event_service.create_event`` and dates each row from
    ``event.created_at`` so creation always precedes ``_edit_instant`` edits.
    """
    if not ctx.event_ids:
        return
    events = (
        (await session.execute(select(Event).where(Event.id.in_(list(ctx.event_ids.values())))))
        .scalars()
        .all()
    )
    session.add_all(
        [
            EventChange(
                event_id=event.id,
                user_id=ctx.created_by,
                field="created",
                old_value=None,
                new_value=event.name,
                created_at=event.created_at,
                updated_at=event.created_at,
            )
            for event in events
        ]
    )
    await session.flush()


async def _build_event_history(session: AsyncSession, ctx: DemoContext) -> None:
    """The demo's edit trail: one event shipped, and two retired."""
    ids = [ctx.event_ids[name] for name, _, _ in _EDITS if name in ctx.event_ids]
    events = {
        event.id: event
        for event in (await session.execute(select(Event).where(Event.id.in_(ids)))).scalars().all()
    }

    for name, days_ago, fields in _EDITS:
        event_id = ctx.event_ids.get(name)
        event = events.get(event_id) if event_id is not None else None
        if event is None:
            continue
        stamp = _edit_instant(ctx.now, days_ago, event.created_at)
        for changed_field, old_value, new_value in fields:
            if changed_field == _DERIVED_FROM_EVENT:
                # ``str``, not ``isoformat``: ``event_service._record_changes``
                # stringifies every tracked value with ``str(new_val)``, so an
                # isoformat here would be the one history row in the demo whose
                # formatting no real edit produces.
                new_value = str(event.sunset_at) if event.sunset_at else None
            session.add(
                EventChange(
                    event_id=event.id,
                    user_id=ctx.created_by,
                    field=changed_field,
                    old_value=old_value,
                    new_value=new_value,
                    created_at=stamp,
                    updated_at=stamp,
                )
            )
    await session.flush()


async def _build_figma_spec(session: AsyncSession, ctx: DemoContext) -> EventPhoto:
    """A figma-kind attachment: embed URL only, no blob and no storage backend."""
    photo = EventPhoto(
        project_id=ctx.project_id,
        event_id=ctx.event_ids["Paywall View"],
        uploaded_by_user_id=ctx.created_by,
        original_filename="Paywall redesign spec",
        content_type="",
        size_bytes=0,
        kind=EventPhotoKind.figma.value,
        external_url=_FIGMA_URL,
        storage_backend=None,
        storage_key=None,
        sort_order=0,
    )
    session.add(photo)
    await session.flush()
    return photo


async def _build_discussion(session: AsyncSession, ctx: DemoContext, photo: EventPhoto) -> None:
    """The team's comment threads. Authored, so they need a real author."""
    if ctx.created_by is None:
        return
    for event_name, days_ago, body, replies in _THREADS:
        event_id = ctx.event_ids.get(event_name)
        if event_id is None:
            continue
        stamp = ctx.now - timedelta(days=days_ago)
        root = EventPhotoComment(
            event_id=event_id,
            user_id=ctx.created_by,
            body=body,
            created_at=stamp,
            updated_at=stamp,
        )
        session.add(root)
        await session.flush()
        for offset, reply in enumerate(replies, start=1):
            reply_at = stamp + timedelta(hours=3 * offset)
            session.add(
                EventPhotoComment(
                    event_id=event_id,
                    parent_id=root.id,
                    user_id=ctx.created_by,
                    body=reply,
                    created_at=reply_at,
                    updated_at=reply_at,
                )
            )
    figma_at = ctx.now - timedelta(days=1)
    session.add(
        EventPhotoComment(
            photo_id=photo.id,
            user_id=ctx.created_by,
            body=_FIGMA_COMMENT,
            created_at=figma_at,
            updated_at=figma_at,
        )
    )
    await session.flush()
