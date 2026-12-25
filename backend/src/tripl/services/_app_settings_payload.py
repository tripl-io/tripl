"""The public payload of a settings resolution (what ``/platform/settings`` answers).

Private half of :mod:`tripl.services.app_settings_service`, which re-exports
every name here; import from the facade.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import __version__
from tripl.config import settings
from tripl.models.worker_queue import WorkerHeartbeat
from tripl.services import migration_status_service
from tripl.services._app_settings_fields import (
    FIELD_SECTIONS,
    READ_ONLY_ENV_FIELDS,
    SettingSource,
    section_payload,
)
from tripl.services._app_settings_sources import (
    ResolvedSettings,
    _setting_source,
    resolve_settings,
)

logger = logging.getLogger(__name__)

#: A worker silent for this long is not counted as active: three missed heartbeats
#: of the supervisor (``SupervisorConfig.heartbeat_seconds``).
_LIVE_WORKER_WINDOW = timedelta(seconds=60)


async def service_settings_payload(
    session: AsyncSession, overrides: dict[str, Any]
) -> dict[str, Any]:
    """Public operator-scope settings for already-read overrides, plus migration status.

    Every router path goes through here so GET and PATCH answer identically:
    the frontend writes the PATCH response straight into its query cache, so a
    field present on one and absent from the other blanks out on the next save.
    """
    return public_service_settings(
        resolve_settings(overrides, None),
        await migration_status_service.get_migration_status(session),
        demo_warehouse=await asyncio.to_thread(_demo_warehouse_status),
        active_workers=await _active_worker_count(session),
    )


async def _active_worker_count(session: AsyncSession) -> int:
    cutoff = datetime.now(UTC) - _LIVE_WORKER_WINDOW
    try:
        count = await session.scalar(
            select(func.count())
            .select_from(WorkerHeartbeat)
            .where(WorkerHeartbeat.heartbeat_at >= cutoff, WorkerHeartbeat.paused.is_(False))
        )
    except OperationalError, ProgrammingError:
        return 0
    return int(count or 0)


def _demo_warehouse_status() -> dict[str, Any] | None:
    """The demo warehouse's status (cached a minute per process); ``None`` if unreadable.

    Off the event loop: reading it may open a connection to the warehouse.
    """
    from tripl.core.demo_warehouse.status import warehouse_status

    try:
        return warehouse_status().as_dict()
    except Exception:
        logger.warning("could not read the demo warehouse status", exc_info=True)
        return None


def public_service_settings(
    resolved: ResolvedSettings,
    migration: migration_status_service.MigrationStatus,
    *,
    demo_warehouse: dict[str, Any] | None = None,
    active_workers: int = 0,
) -> dict[str, Any]:
    # Here, not at the top: telemetry_service reaches llm_service, which imports
    # the app_settings_service facade this module is part of.
    from tripl.services import telemetry_service

    values = resolved.values
    sections: dict[str, dict[str, Any]] = {}
    sources: dict[str, SettingSource] = {}
    for section, section_fields in FIELD_SECTIONS.items():
        sections[section] = section_payload(section_fields, values)
        for field in section_fields:
            sources[f"{section}.{field}"] = resolved.sources[field]
    # No operator override can exist for these — they are outside EDITABLE_FIELDS
    # — so for the operator the only question they can answer is delivered-
    # versus-default, which is exactly the one an operator verifying
    # SEARCH_EMBEDDING_BASE_URL is asking. An organization's own endpoint
    # (F20 PR10) reads "org" from the resolution.
    for field in READ_ONLY_ENV_FIELDS:
        sources[f"ai.{field}"] = resolved.sources.get(
            field, _setting_source(field, getattr(settings, field), {})
        )
    sections["ai"].update(
        search_embedding_dimensions=settings.search_embedding_dimensions,
        search_embedding_base_url=values["search_embedding_base_url"],
    )

    return {
        **sections,
        "system": {
            "version": __version__,
            "edition": telemetry_service.edition(),
            "debug": settings.debug,
            "database_url_configured": bool(settings.database_url),
            "sync_database_url_configured": bool(settings.sync_database_url),
            "active_workers": active_workers,
            "redis_url_configured": bool(settings.redis_url),
            "encryption_key_configured": bool(settings.encryption_key),
            "openai_api_key_configured": bool(settings.openai_api_key),
            "alembic_revision": migration.applied_revision,
            "alembic_head_revision": migration.head_revision,
            "alembic_up_to_date": migration.up_to_date,
            "demo_warehouse": demo_warehouse,
        },
        "overridden_fields": list(resolved.overridden_fields),
        "sources": sources,
    }
