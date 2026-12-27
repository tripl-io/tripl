"""Shared sync SQLAlchemy engine + session factory for background worker tasks.

Each worker child process creates ONE engine on first use (lazy), sized via
``worker_db_pool_size`` / ``worker_db_max_overflow`` (2+2 by default because
each child runs one task at a time), then every task checks out a session
from that pool.

Tests point every task at their own database with ``set_worker_session_factory``.
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from tripl.config import settings
from tripl.db_config import (
    POOL_PRE_PING,
    POOL_RECYCLE_SECONDS,
    postgres_connect_args,
)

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
    """Drop the inherited engine and pool so a forked child rebuilds its own.

    Forked children inherit any live PostgreSQL socket from the supervisor and
    would interleave protocol traffic across processes. ``dispose(close=False)``
    releases pool references without closing the parent's file descriptor.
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
