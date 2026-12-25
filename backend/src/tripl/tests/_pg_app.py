"""The application on PostgreSQL."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from tripl.database import get_session
from tripl.main import app
from tripl.models import Base
from tripl.tests._pg_url import _engine_or_skip, asyncpg_url


@dataclass(frozen=True)
class _PgApp:
    client: AsyncClient
    sessions: async_sessionmaker[AsyncSession]


# The search index is written in the same transaction as the plan, through the
# text search configurations the migrations create. ``create_all`` does not run
# migrations, so a stand-in of each is made here; what they stem is beside the
# point of these tests. Left in place afterwards: they are idempotent here and
# no other gate on this database names them.
_SEARCH_CONFIGURATIONS = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_ts_config WHERE cfgname = 'tripl_search') THEN
        CREATE TEXT SEARCH CONFIGURATION tripl_search (COPY = simple);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_ts_config WHERE cfgname = 'tripl_search_surface') THEN
        CREATE TEXT SEARCH CONFIGURATION tripl_search_surface (COPY = simple);
    END IF;
END
$$
"""

# Every connection the app makes in these tests says so, and teardown ends
# exactly those; the rest of the gate's connections are none of its business.
_APPLICATION_NAME = "tripl_batch18_merge_races"
_END_OUR_SESSIONS = """
SELECT pg_terminate_backend(pid) FROM pg_stat_activity
WHERE datname = current_database() AND application_name = :name
"""


@pytest.fixture
async def pg_app() -> AsyncIterator[_PgApp]:
    """The real app on a clean PostgreSQL schema, signed in as its first owner."""
    sync_engine = _engine_or_skip()
    Base.metadata.drop_all(sync_engine)
    Base.metadata.create_all(sync_engine)
    with sync_engine.begin() as connection:
        connection.execute(text(_SEARCH_CONFIGURATIONS))
    async_engine = create_async_engine(
        asyncpg_url(), connect_args={"server_settings": {"application_name": _APPLICATION_NAME}}
    )
    sessions = async_sessionmaker(async_engine, expire_on_commit=False)

    async def pg_session() -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    previous = app.dependency_overrides.get(get_session)
    app.dependency_overrides[get_session] = pg_session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            registered = await client.post(
                "/api/v1/auth/register",
                json={"email": "pg@example.com", "password": "Password123!", "name": "PG"},
            )
            assert registered.status_code == 201, registered.text
            yield _PgApp(client=client, sessions=sessions)
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_session, None)
        else:
            app.dependency_overrides[get_session] = previous
        # A failed assertion can leave a request in flight holding row locks,
        # and drop_all would wait on them for ever: end those sessions first,
        # so a failure fails instead of hanging the job.
        with sync_engine.begin() as connection:
            connection.execute(text(_END_OUR_SESSIONS), {"name": _APPLICATION_NAME})
        await async_engine.dispose()
        Base.metadata.drop_all(sync_engine)
        sync_engine.dispose()
