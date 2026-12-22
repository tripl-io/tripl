"""Settings rows for tests whose project was created through the API.

A new project already has a ``ProjectAnomalySettings`` row, one per project, so a
test that wants other values updates it, and a test about a project from before
that removes it.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.project_anomaly_settings import ProjectAnomalySettings


async def set_anomaly_settings(session: AsyncSession, project_id: uuid.UUID, **values: Any) -> None:
    """Lay ``values`` over the project's row, without committing."""
    row = await session.scalar(
        select(ProjectAnomalySettings).where(ProjectAnomalySettings.project_id == project_id)
    )
    assert row is not None
    for name, value in values.items():
        setattr(row, name, value)


async def drop_anomaly_settings(session: AsyncSession, project_id: uuid.UUID) -> None:
    """Leave the project as one created before the row was written, and commit."""
    await session.execute(
        delete(ProjectAnomalySettings).where(ProjectAnomalySettings.project_id == project_id)
    )
    await session.commit()
