"""The warehouse adapter and the async-session bridge of the worker task modules."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from tripl.config import settings
from tripl.core.adapters import registry as adapter_registry
from tripl.db_config import postgres_connect_args

if TYPE_CHECKING:
    from tripl.core.adapters.base import BaseAdapter
    from tripl.models.data_source import DataSource


def _build_adapter(ds: DataSource) -> BaseAdapter:
    """Canonical warehouse-adapter builder shared by the worker task modules."""
    return adapter_registry.build_adapter(ds)


def run_in_worker_session[T](fn: Callable[[AsyncSession], Awaitable[T]]) -> T:
    """Run an async service from a sync worker task and return its value.

    Builds a THROWAWAY ``NullPool`` async engine that lives and dies inside this
    call's event loop: asyncpg binds each connection to the loop that opened it,
    so a pooled module-global engine cannot be reused across the fresh
    ``asyncio.run`` loop each task invocation creates.
    """

    async def _run() -> T:
        engine = create_async_engine(
            settings.database_url,
            poolclass=NullPool,
            connect_args=postgres_connect_args(settings.database_url),
        )
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as session:
                return await fn(session)
        finally:
            await engine.dispose()

    return asyncio.run(_run())
