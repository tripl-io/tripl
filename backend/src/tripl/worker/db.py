"""Shared sync SQLAlchemy engine + session factory for background worker tasks.

Each worker child process creates ONE engine on first use (lazy), sized via
``worker_db_pool_size`` / ``worker_db_max_overflow`` (2+2 by default because
each child runs one task at a time), then every task checks out a session
from that pool.

Tests point every task at their own database with ``set_worker_session_factory``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from sqlalchemy import Engine, create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from tripl.config import settings
from tripl.db_config import (
    POOL_PRE_PING,
    POOL_RECYCLE_SECONDS,
    postgres_connect_args,
)

if TYPE_CHECKING:
    from tripl.core.adapters.base import BaseAdapter
    from tripl.models.data_source import DataSource

_engine: Engine | None = None
_session_local: sessionmaker[Session] | None = None
_session_factory: Callable[[], Session] | None = None


def _ensure_initialized() -> sessionmaker[Session]:
    global _engine, _session_local
    if _session_local is None:
        _engine = create_engine(
            settings.sync_database_url,
            connect_args=postgres_connect_args(settings.sync_database_url),
            echo=settings.debug,
            pool_size=settings.worker_db_pool_size,
            max_overflow=settings.worker_db_max_overflow,
            pool_pre_ping=POOL_PRE_PING,
            pool_recycle=POOL_RECYCLE_SECONDS,
        )
        _session_local = sessionmaker(_engine, expire_on_commit=False)
    return _session_local


def dispose_engine() -> None:
    """Drop the inherited engine + pool so the current process rebuilds its own.

    Fork-safety: the supervisor may initialize ``_engine`` before it forks the
    worker children (e.g. a startup read through ``SyncSessionLocal``). Forked
    children inherit that engine and its live TCP socket, so tasks running in
    different children would interleave protocol traffic on ONE shared Postgres
    connection and read each other's results. Each forked child calls this from
    ``supervisor._child_main`` to discard the inherited pool; the next
    ``SyncSessionLocal`` then lazily rebuilds a fresh engine+pool owned by the
    current process.

    ``dispose(close=False)`` releases the pool's references WITHOUT closing the
    inherited fd — the parent still owns that socket, so we must not close it
    from a child. A no-op when the engine was never initialized.
    """
    global _engine, _session_local
    if _engine is not None:
        _engine.dispose(close=False)
    _engine = None
    _session_local = None


def SyncSessionLocal() -> Session:  # emulates sessionmaker() call shape
    """Return a new sync Session from the shared engine pool."""
    return _ensure_initialized()()


def set_worker_session_factory(factory: Callable[[], Session] | None) -> None:
    """Open every task's session from ``factory``; ``None`` restores the engine pool."""
    global _session_factory
    _session_factory = factory


def _get_sync_session() -> Session:
    """Canonical sync-session factory shared by every worker task module.

    The factory is read per call: task modules import this function by name.
    """
    return (_session_factory or SyncSessionLocal)()


def _build_adapter(ds: DataSource) -> BaseAdapter:
    """Canonical warehouse-adapter builder shared by the worker task modules."""
    from tripl.core.adapters.registry import build_adapter

    return build_adapter(ds)


async def run_with_async_worker_session(run: Callable[[AsyncSession], Awaitable[None]]) -> None:
    """Async bridge for a worker task that reuses async services.

    Builds a THROWAWAY ``NullPool`` async engine that lives and dies inside the
    current event loop and is disposed before it closes: asyncpg binds each
    connection to the loop that opened it, so a pooled module-global engine
    cannot be reused across the fresh ``asyncio.run`` loop each task invocation
    creates. Moved here from ``worker.tasks.implementation_tickets`` so the
    health snapshot task (F15) can share it.
    """
    engine = create_async_engine(
        settings.database_url,
        poolclass=NullPool,
        connect_args=postgres_connect_args(settings.database_url),
    )
    try:
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        async with session_factory() as session:
            await run(session)
    finally:
        await engine.dispose()
