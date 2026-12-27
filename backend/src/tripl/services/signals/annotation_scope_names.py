"""Human names for the ``(scope_type, scope_ref)`` pairs signals and notes hang on.

The ref is an id: an event, an event type, a catalog metric, or — for
``project_total`` — the scan config whose total it is. Annotations and planned
events name a project total after its scan, the title its chart shows; a list of
signals names it :data:`PROJECT_TOTAL_NAME`. Resolved in one query per scope
type, and only within the project, so a ref that names another project's row (or
a deleted one) resolves to nothing.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from tripl.models.domain_enums import MetricScopeType
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.metric_definition import MetricDefinition
from tripl.models.scan_config import ScanConfig

ScopeKey = tuple[str, str]

PROJECT_TOTAL_NAME = "Project total"

# Maps each scope_type to its (id column, project column, label column).
_SCOPE_COLUMNS: dict[str, tuple[InstrumentedAttribute[Any], ...]] = {
    "event": (Event.id, Event.project_id, Event.name),
    "event_type": (EventType.id, EventType.project_id, EventType.display_name),
    "metric": (MetricDefinition.id, MetricDefinition.project_id, MetricDefinition.display_name),
    "project_total": (ScanConfig.id, ScanConfig.project_id, ScanConfig.name),
}


def _as_uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


async def resolve_scope_names(
    session: AsyncSession,
    project_id: uuid.UUID,
    scopes: Iterable[tuple[str | None, str | None]],
    *,
    project_total_label: str | None = None,
) -> dict[ScopeKey, str]:
    """``{(scope_type, scope_ref): name}`` for every scope that resolves.

    ``project_total_label`` names every project total; ``None`` names each one
    after its scan.
    """
    names: dict[ScopeKey, str] = {}
    # Refs are parsed here, not cast in SQL: a cast of ``scope_ref`` to a native
    # UUID behaves differently on PostgreSQL and SQLite.
    refs: dict[str, dict[uuid.UUID, set[str]]] = defaultdict(lambda: defaultdict(set))
    for scope_type, scope_ref in scopes:
        if scope_type is None or scope_ref is None:
            continue
        if scope_type == MetricScopeType.project_total.value and project_total_label is not None:
            names[(str(scope_type), scope_ref)] = project_total_label
            continue
        parsed = _as_uuid(scope_ref)
        if parsed is not None and scope_type in _SCOPE_COLUMNS:
            refs[str(scope_type)][parsed].add(scope_ref)

    for scope_type, wanted in refs.items():
        id_column, project_column, label_column = _SCOPE_COLUMNS[scope_type]
        rows = await session.execute(
            select(id_column, label_column).where(
                id_column.in_(wanted), project_column == project_id
            )
        )
        for row_id, label in rows.all():
            for scope_ref in wanted[row_id]:
                names[(scope_type, scope_ref)] = str(label)
    return names
