"""Resolve or auto-create the ``EventType`` a grouped scan writes into.

Lives in ``worker.utils`` so ``worker.tasks.scan`` does not import the metrics
task graph. Both manual runs and scheduled collections go through this helper
so both leave the catalog in the same state.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.adapters.base import ColumnInfo
from tripl.core.analyzers._event_generator_lock import lock_project_catalog
from tripl.core.analyzers.cardinality import _is_json_type
from tripl.core.errors import CollectionError
from tripl.core.plan_scope import main_branch_id
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition

logger = logging.getLogger(__name__)

# What ``event_types.name`` can hold (``models.event_type``: ``String(100)``),
# and the same bound the API already enforces on a hand-created event type
# (``schemas.event_type.EventTypeCreate``: ``min_length=1, max_length=100``).
# The catalog has ONE rule for what an event type may be called; a path that
# auto-creates must not be allowed to write a row a person could not.
EVENT_TYPE_NAME_MAX_LEN = 100

# How much of an over-long value the refusal quotes back. Keep it short:
# ``user_facing_error`` cuts a message to 500 characters from the right, and the
# advice at the end ("pick a different Event name column") would be lost first.
# The value is quoted with ``repr``, which can make it several times longer.
_NAME_PREVIEW_LEN = 40


def _elide(value: str) -> str:
    if len(value) <= _NAME_PREVIEW_LEN:
        return value
    return value[: _NAME_PREVIEW_LEN - 3] + "..."


def event_type_name_rejection(value: str) -> str | None:
    """Return why a warehouse group value cannot name an event type, or ``None``.

    Never strip, shorten or suffix a value: ``metrics.catalog_sync`` and the dry run look
    the type up by the raw group value, padding included. Shortening could also merge two
    values into one type. The reason has no "Scan failed:" prefix.
    """
    # ``analyze_cardinality_grouped`` maps NULL group cells to ``""``; reject
    # blank names so NULL rows do not create an unrenderable nameless event type.
    if not value.strip():
        return (
            "The Event name column produced a blank value, which cannot name an "
            "event type. Exclude those rows in the scan's query, or pick a "
            "different Event name column."
        )
    if len(value) > EVENT_TYPE_NAME_MAX_LEN:
        return (
            f"The Event name column produced a {len(value)}-character value, "
            f"longer than the {EVENT_TYPE_NAME_MAX_LEN} characters an event "
            f"type name can hold: {_elide(value)!r}. Shorten it in the scan's "
            "query, or pick a different Event name column."
        )
    return None


def ensure_event_type_with_fields(
    session: Session,
    project_id: uuid.UUID,
    et_name: str,
    columns: list[ColumnInfo],
    skip_columns: set[str],
) -> EventType:
    """Find or auto-create an EventType with FieldDefinitions for all columns."""
    # Validate before the lookup: a blank name could match an existing blank row
    # and keep feeding it. Do not rely on the insert to fail, because SQLite does
    # not enforce the column length. ``tasks.scan_dry_run._dry_run_targets`` applies
    # the same check but only reports the reason.
    rejection = event_type_name_rejection(et_name)
    if rejection is not None:
        raise CollectionError(rejection)
    # Before the first shared insert; see ``lock_project_catalog``.
    lock_project_catalog(session, project_id)

    # Scans and metrics collection target the main plan; a working branch
    # deep-copies event types under the same names, so the lookup must be
    # branch-scoped — and the created row must land on main, which it does
    # because ``EventType.branch_id``'s column default resolves to it.
    et = session.execute(
        select(EventType).where(
            EventType.project_id == project_id,
            EventType.branch_id == main_branch_id(session, project_id),
            EventType.name == et_name,
        )
    ).scalar_one_or_none()

    if et is None:
        et = EventType(
            id=uuid.uuid4(),
            project_id=project_id,
            name=et_name,
            display_name=et_name,
            description="Auto-created from metrics collection",
        )
        session.add(et)
        session.flush()
        logger.info(f"Auto-created event type {et_name!r}")

    existing_fds = {fd.name for fd in et.field_definitions}
    for col in columns:
        if col.name in skip_columns:
            continue
        if col.name in existing_fds:
            continue
        fd = FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=et.id,
            name=col.name,
            display_name=col.name,
            field_type="json" if _is_json_type(col.type_name) else "string",
            is_required=False,
            description=f"Auto-created ({col.type_name})",
        )
        session.add(fd)

    session.flush()
    session.refresh(et)
    return et
