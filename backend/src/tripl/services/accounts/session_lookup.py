"""Session-token lookup for cookie authentication."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from tripl.auth_utils import hash_session_token
from tripl.models.user_session import UserSession


async def get_session_by_token(session: AsyncSession, session_token: str) -> UserSession | None:
    """Return the live session and user for ``session_token``, or ``None`` if invalid.

    The auth dependency reads ``auth_method`` and ``sso_organization_id`` from
    the returned row to enforce organization SSO requirements.
    """
    statement = (
        select(UserSession)
        .options(selectinload(UserSession.user))
        .where(UserSession.session_token_hash == hash_session_token(session_token))
    )
    db_session = await session.scalar(statement)
    if db_session is None:
        return None

    if (
        db_session.expires_at <= datetime.now(UTC)
        or db_session.credential_epoch != db_session.user.credential_epoch
    ):
        await session.delete(db_session)
        await session.commit()
        return None

    return db_session
