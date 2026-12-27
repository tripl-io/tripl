"""Catalog ordering by health score, least healthy first.

``GET /events?order_by=health`` cannot sort in SQL because scores combine data
from many tables. This module scores the full filtered id set in one batched pass,
sorts by ``(score, name, id)`` and loads ORM rows only for the requested page.

Ordered id lists are cached per ``(project, filter)`` for
``HEALTH_SORT_CACHE_TTL_SECONDS``. Offset 0 always scores fresh and replaces
the entry. Later pages slice the cached list, so a mid-scroll score change does
not duplicate or skip events. An expired entry or a changed filter parameter,
such as a moving timestamp, rescores the page and loses that guarantee.
"""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import noload

from tripl import cache
from tripl.models.event import Event
from tripl.services.events import event_health_service

# Long enough for a reader to scroll the catalog, short enough that a new
# drift or verdict shows in the order within a minute.
HEALTH_SORT_CACHE_TTL_SECONDS = 60


def _filter_digest(session: AsyncSession, id_query: Select[*tuple[Any, ...]]) -> str:
    """A stable hash of the filtered id query's SQL and its bound parameters."""
    compiled = id_query.compile(dialect=session.get_bind().dialect)
    params = sorted((name, repr(value)) for name, value in compiled.params.items())
    return hashlib.sha256(f"{compiled}|{params}".encode()).hexdigest()


async def _ordered_ids(
    session: AsyncSession, project_id: uuid.UUID, id_query: Select[*tuple[Any, ...]], *, fresh: bool
) -> list[uuid.UUID]:
    key = cache.key_health_sort(project_id, _filter_digest(session, id_query))
    if not fresh:
        cached = await cache.get_json(key)
        if isinstance(cached, list):
            try:
                return [uuid.UUID(str(value)) for value in cached]
            except ValueError:
                await cache.delete(key)
    ordered_ids = await event_health_service.health_sorted_ids(session, project_id, id_query)
    await cache.set_json(
        key, [str(event_id) for event_id in ordered_ids], HEALTH_SORT_CACHE_TTL_SECONDS
    )
    return ordered_ids


async def order_page_by_health(
    session: AsyncSession,
    project_id: uuid.UUID,
    filtered_query: Select[*tuple[Any, ...]],
    offset: int,
    limit: int,
) -> list[Event]:
    """One catalog page of ``filtered_query`` ordered least healthy first."""
    id_query = select(Event.id, Event.name)
    if filtered_query.whereclause is not None:
        id_query = id_query.where(filtered_query.whereclause)
    ordered_ids = await _ordered_ids(session, project_id, id_query, fresh=offset == 0)
    page = ordered_ids[offset : offset + limit]
    if not page:
        return []
    result = await session.execute(
        select(Event).where(Event.id.in_(page)).options(noload(Event.event_type))
    )
    by_id = {event.id: event for event in result.scalars().all()}
    return [by_id[event_id] for event_id in page if event_id in by_id]
