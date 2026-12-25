"""The per-project lock that serialises catalog writers."""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

# Namespace for the catalog writers' advisory lock, so its keys cannot collide
# with the single-key per-project lock the demo runtime takes.
_CATALOG_LOCK_NAMESPACE = 0x74726C63


def lock_project_catalog(session: Session, project_id: uuid.UUID) -> None:
    """Serialise catalog writers of one project until the caller's transaction ends.

    Several scan configs of one project can sync the same event type in the same
    scheduler tick. Each deletes stale ``variable_values`` rows it read earlier and
    inserts fresh ones, so without a lock the second writer's INSERT meets the
    first one's committed row on ``uq_variable_value_context`` and its whole
    collection fails. The lock is taken before the variable index
    is read, so the second writer plans against what the first committed.
    The apply-groups pass takes it before loading the events it folds, so a scan
    never records a context for an event that pass has just deleted.
    ``ensure_event_type_with_fields`` takes it too, because it inserts shared
    event types and field definitions before ``generate_events``: a writer that
    inserted those and then waited here would deadlock against the holder.
    Advisory locks are re-entrant within a session, so the second call is free.

    No-op off PostgreSQL: SQLite tests are single-connection.
    """
    bind = session.get_bind()
    if bind.dialect.name != "postgresql":
        return
    key = int.from_bytes(project_id.bytes[:4], "big", signed=True)
    session.execute(
        text("SELECT pg_advisory_xact_lock(:namespace, :key)"),
        {"namespace": _CATALOG_LOCK_NAMESPACE, "key": key},
    )
