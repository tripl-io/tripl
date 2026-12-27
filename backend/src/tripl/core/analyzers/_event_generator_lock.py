"""The per-project lock that serialises catalog writers."""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

# Namespace for the catalog writers' advisory lock, so its keys cannot collide
# with the single-key per-project lock the demo runtime takes.
_CATALOG_LOCK_NAMESPACE = 0x74726C63


def lock_project_catalog(session: Session, project_id: uuid.UUID) -> None:
    """Serialize catalog writers for one project until the caller's transaction ends.

    Take it before reading the variable index: a stale read makes the INSERT fail on
    ``uq_variable_value_context``. Take it before apply-groups loads events: a scan
    could otherwise record a context for an event that pass deletes. Take it before
    inserting shared event types or fields: a writer that inserts first and then waits
    here deadlocks with the holder. Re-entrant within a session. No-op off PostgreSQL.
    """
    bind = session.get_bind()
    if bind.dialect.name != "postgresql":
        return
    key = int.from_bytes(project_id.bytes[:4], "big", signed=True)
    session.execute(
        text("SELECT pg_advisory_xact_lock(:namespace, :key)"),
        {"namespace": _CATALOG_LOCK_NAMESPACE, "key": key},
    )
