"""Per-project advisory lock shared by detection passes and planned-event writers."""

from __future__ import annotations

import uuid

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

# Namespace of the per-project anomaly lock, so its keys cannot collide with the
# catalog writers' lock, which uses the same two-key form.
_ANOMALY_LOCK_NAMESPACE = 0x74726C61

# How long a request waits. A detection pass can hold the lock for minutes, and a
# waiting request holds one of the few pooled API connections.
REQUEST_LOCK_TIMEOUT_MS = 5000
_LOCK_NOT_AVAILABLE = "55P03"
PASS_RUNNING_DETAIL = (
    "Anomaly detection is running for this project, so the change was not saved. "
    "Try again in a few minutes."
)


def lock_project_anomalies(session: Session, project_id: uuid.UUID) -> None:
    """Serialise a project's detection passes and planned-event writes until transaction end.

    Both retag the whole project's anomalies, so two of them holding different rows
    would deadlock. Take it before the first write to ``metric_anomalies`` or
    ``planned_events``. Code that only deletes anomalies does not take it, and can
    still deadlock with a holder. Re-entrant. No-op off PostgreSQL.
    """
    if session.get_bind().dialect.name != "postgresql":
        return
    session.execute(
        text("SELECT pg_advisory_xact_lock(:namespace, :key)"),
        {
            "namespace": _ANOMALY_LOCK_NAMESPACE,
            "key": int.from_bytes(project_id.bytes[:4], "big", signed=True),
        },
    )


async def lock_project_anomalies_for_request(session: AsyncSession, project_id: uuid.UUID) -> None:
    """:func:`lock_project_anomalies` with a bounded wait; 409 when it runs out.

    Rows read before this call can be stale once it returns: read them after it.
    """
    if session.get_bind().dialect.name != "postgresql":
        return
    await session.execute(text(f"SET LOCAL lock_timeout = {REQUEST_LOCK_TIMEOUT_MS}"))
    try:
        await session.run_sync(lock_project_anomalies, project_id)
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != _LOCK_NOT_AVAILABLE:
            raise
        raise HTTPException(status_code=409, detail=PASS_RUNNING_DETAIL) from exc
    # Only the advisory wait is bounded: a row lock timing out later would be a 500.
    await session.execute(text("SET LOCAL lock_timeout TO DEFAULT"))
