"""Shared SQLAlchemy connection-pool and PostgreSQL session settings.

``tripl.database`` uses all pool constants for the API async engine.
``tripl.jobs.db`` and ``tripl.worker.supervisor`` share ``POOL_PRE_PING``,
``POOL_RECYCLE_SECONDS``, and ``postgres_connect_args`` (``jobs.db`` sizes its
pool from ``worker_db_pool_size`` and ``worker_db_max_overflow``).
``tripl.worker.db.run_in_worker_session`` uses ``NullPool`` instead of pooling
because ``asyncpg`` binds connections to the event loop that opened them.
"""

from __future__ import annotations

from sqlalchemy.engine import make_url


def postgres_connect_args(url: str) -> dict[str, object]:
    """Pin application PostgreSQL sessions to UTC across async and sync drivers."""
    driver = make_url(url).drivername
    if driver == "postgresql+asyncpg":
        return {"server_settings": {"TimeZone": "UTC"}}
    if driver in {"postgresql+psycopg", "postgresql+psycopg2"}:
        return {"options": "-c TimeZone=UTC"}
    return {}


# Base size of the connection pool kept open per engine.
POOL_SIZE = 5

# Additional connections allowed beyond POOL_SIZE under load.
MAX_OVERFLOW = 10

# Test connections for liveness on checkout to avoid handing out stale ones.
POOL_PRE_PING = True

# Recycle connections older than this many seconds to dodge server-side timeouts.
POOL_RECYCLE_SECONDS = 1800
