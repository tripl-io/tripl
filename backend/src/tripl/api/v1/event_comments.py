from __future__ import annotations

import uuid

from fastapi import APIRouter

from tripl.api.audit import AuditDep
from tripl.api.deps import EditorUserDep, SessionDep
from tripl.schemas.event_photo import (
    EventCommentActionRequest,
    EventPhotoCommentCreate,
    EventPhotoCommentResponse,
)
from tripl.services.events import event_comment_service

# A sibling of the photo threads under the same event prefix, not nested under
# a photo: this discussion is about the event and must work without a photo.
router = APIRouter(
    prefix="/projects/{slug}/events/{event_id}/comments",
    tags=["event-comments"],
)


@router.get("", response_model=list[EventPhotoCommentResponse])
async def list_event_comments(
    session: SessionDep,
    slug: str,
    event_id: uuid.UUID,
) -> list[EventPhotoCommentResponse]:
    comments = await event_comment_service.list_comments(session, slug, event_id)
    return [EventPhotoCommentResponse.model_validate(comment) for comment in comments]


@router.post("", response_model=EventPhotoCommentResponse, status_code=201)
async def create_event_comment(
    session: SessionDep,
    slug: str,
    event_id: uuid.UUID,
    data: EventPhotoCommentCreate,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> EventPhotoCommentResponse:
    comment = await event_comment_service.create_comment(
        session,
        slug,
        event_id,
        body=data.body,
        parent_id=data.parent_id,
        user_id=current_user.id,
    )
    await audit("event_comment.create", target_id=comment.id, payload={"event_id": str(event_id)})
    return EventPhotoCommentResponse.model_validate(comment)


@router.post("/{comment_id}/actions", response_model=EventPhotoCommentResponse)
async def apply_event_comment_action(
    session: SessionDep,
    slug: str,
    event_id: uuid.UUID,
    comment_id: uuid.UUID,
    data: EventCommentActionRequest,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> EventPhotoCommentResponse:
    """Resolve, snooze, or reopen an event comment thread. Requires editor access."""
    comment = await event_comment_service.apply_comment_action(
        session,
        slug,
        event_id,
        comment_id,
        data,
        user_id=current_user.id,
    )
    await audit(
        "event_comment.action",
        target_id=comment_id,
        payload={"event_id": str(event_id), "action": data.action},
    )
    return EventPhotoCommentResponse.model_validate(comment)


@router.delete("/{comment_id}", status_code=204)
async def delete_event_comment(
    session: SessionDep,
    slug: str,
    event_id: uuid.UUID,
    comment_id: uuid.UUID,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> None:
    await event_comment_service.delete_comment(
        session, slug, event_id, comment_id, user=current_user
    )
    await audit("event_comment.delete", target_id=comment_id, payload={"event_id": str(event_id)})
