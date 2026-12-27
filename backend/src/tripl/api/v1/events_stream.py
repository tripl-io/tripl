"""Project-scoped one-way Server-Sent Events stream (``/events/stream``).

Relays committed state changes to browsers. Mounted behind authentication,
project-scoped API key fencing, and project membership (401 anonymous, 404 for
non-members and wrong-project keys).

Those checks run only when the stream opens, and a stream can live for hours. It
therefore re-checks the credential and project membership every
:data:`MEMBERSHIP_RECHECK_SECONDS`, so a removed member or a revoked credential
stops receiving events. A re-check that fails with an error also ends the stream.
Excluded from OpenAPI (``include_in_schema=False``) because browsers consume it
via ``EventSource``.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tripl import database, realtime
from tripl.api.deps import CurrentUserDep, SessionDep
from tripl.services.accounts import auth_service
from tripl.services.projects import project_access
from tripl.services.projects.project_lookup import resolve_project_id

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/projects/{slug}/events", tags=["events"])

# Streaming-friendly headers: disable caching and proxy buffering so events flush
# immediately (nginx honours ``X-Accel-Buffering: no``).
_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}


# How often an open stream re-checks that its caller is still a member. One
# heartbeat interval: the generator consults the guard on every heartbeat and
# every event, and this bounds the queries to one per interval per stream.
MEMBERSHIP_RECHECK_SECONDS = realtime.HEARTBEAT_SECONDS


def membership_guard(
    *,
    user_id: uuid.UUID,
    project_id: uuid.UUID,
    is_disconnected: Callable[[], Awaitable[bool]],
    user_session_id: uuid.UUID | None = None,
    api_key_id: uuid.UUID | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    interval_seconds: float = MEMBERSHIP_RECHECK_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> Callable[[], Awaitable[bool]]:
    """Return an ``is_disconnected`` callback that also ends revoked streams.

    Every ``interval_seconds``, verifies that the opening session or API key is
    still live and the caller is still a project member. Fails closed on error
    and stays revoked once triggered.
    """
    factory = session_factory if session_factory is not None else database.async_session
    last_checked = clock()
    revoked = False

    async def should_stop() -> bool:
        nonlocal last_checked, revoked
        if revoked or await is_disconnected():
            return True
        now = clock()
        if now - last_checked < interval_seconds:
            return False
        last_checked = now
        try:
            revoked = not (
                await auth_service.credential_still_live(
                    factory, user_session_id=user_session_id, api_key_id=api_key_id
                )
                and await project_access.still_member(
                    factory, user_id=user_id, project_id=project_id
                )
            )
        except Exception:
            logger.warning(
                "SSE membership re-check failed; ending the stream",
                extra={"project_id": str(project_id), "user_id": str(user_id)},
                exc_info=True,
            )
            revoked = True
        return revoked

    return should_stop


def _parse_last_event_id(request: Request) -> int | None:
    """Reconnect cursor from the ``Last-Event-ID`` header or ``?last_event_id=``.

    ``EventSource`` resends the header natively; a manual reconnect (custom
    backoff) passes the query param instead. Malformed values are ignored.
    """
    raw = request.headers.get("Last-Event-ID") or request.query_params.get("last_event_id")
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError, TypeError:
        return None


@router.get("/stream", include_in_schema=False)
async def stream_project_events(
    slug: str,
    request: Request,
    session: SessionDep,
    user: CurrentUserDep,
    # Optional cap on events/heartbeats before the server closes the stream (the
    # client reconnects). Unset in production = an open-ended stream; tests pass
    # ``0`` for a finite greet-and-close response (ASGITransport buffers the whole
    # body, so an unbounded stream can't be read over the test transport).
    max_events: Annotated[int | None, Query(ge=0)] = None,
) -> StreamingResponse:
    # 404 an unknown/foreign project for a session user (a project-scoped API key
    # was already fenced to its own project by the router-level dependency).
    project_id = await resolve_project_id(session, slug)
    user_id = user.id
    # The credential this request authenticated with, re-checked while the
    # stream is open: authentication alone runs only once, here.
    user_session_id: uuid.UUID | None = getattr(request.state, "user_session_id", None)
    api_key_id: uuid.UUID | None = getattr(request.state, "api_key_id", None)

    last_event_id = _parse_last_event_id(request)
    # The response may live for hours; release the transaction and pooled
    # connection used by authentication and project lookup before streaming.
    await session.close()
    # Subscribe by project_id (not slug) so same-named projects across
    # organizations never share a stream; slug is only echoed in ``hello``.
    generator = realtime.project_response_stream(
        project_id=project_id,
        slug=slug,
        last_event_id=last_event_id,
        is_disconnected=membership_guard(
            user_id=user_id,
            project_id=project_id,
            is_disconnected=request.is_disconnected,
            user_session_id=user_session_id,
            api_key_id=api_key_id,
        ),
        max_messages=max_events,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )
