"""Shared helper for deleting signal verdict rows and their chart annotations.

Used by ``signal_verdict_service`` (replace/clear) and ``alerting_deliveries``
(pruning stale rows when an incident moves) so ``Expected`` chart annotations
are always removed with their verdict row. Kept free of service imports to
avoid an import cycle with the alerting services.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.chart_annotation import ChartAnnotation
from tripl.models.signal_triage import SignalTriage


async def delete_verdict_rows(
    session: AsyncSession, project_id: uuid.UUID, rows: Iterable[SignalTriage]
) -> int:
    """Delete ``rows`` and the chart annotation each one wrote. DOES NOT COMMIT."""
    deleted = 0
    for row in rows:
        if row.annotation_id is not None:
            await session.execute(
                delete(ChartAnnotation).where(
                    ChartAnnotation.id == row.annotation_id,
                    ChartAnnotation.project_id == project_id,
                )
            )
        await session.delete(row)
        deleted += 1
    return deleted
