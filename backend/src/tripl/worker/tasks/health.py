"""Daily plan health snapshots and retention pruning.

``snapshot_project_health`` scores every project's main plan once a day into
``project_health_snapshots`` for the Overview trend and weekly digest. Prunes
rows past ``SNAPSHOT_RETENTION_DAYS`` (or ``demo_warehouse_retention_days`` for
demos). Runs async ``event_health_service`` via ``run_in_worker_session``,
isolating per-project failures; includes demos because there is no egress.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.config import settings
from tripl.jobs.catalog import SNAPSHOT_PROJECT_HEALTH
from tripl.models.project import Project
from tripl.models.project_health_snapshot import ProjectHealthSnapshot
from tripl.services.events import event_health_service
from tripl.services.events.health_weights import SNAPSHOT_RETENTION_DAYS
from tripl.services.orgs.active_org_scope import project_in_active_org
from tripl.worker.db import run_in_worker_session
from tripl.worker.registry import worker_task

logger = logging.getLogger(__name__)


async def upsert_snapshot(
    session: AsyncSession,
    project_id: uuid.UUID,
    day: date,
    summary: event_health_service.HealthAggregate,
) -> ProjectHealthSnapshot:
    """Write ``summary`` as the project's row for ``day``, replacing an earlier one."""
    values = event_health_service.snapshot_payload(summary)
    existing: ProjectHealthSnapshot | None = await session.scalar(
        select(ProjectHealthSnapshot).where(
            ProjectHealthSnapshot.project_id == project_id,
            ProjectHealthSnapshot.day == day,
        )
    )
    if existing is None:
        existing = ProjectHealthSnapshot(project_id=project_id, day=day, **values)
        session.add(existing)
    else:
        for column, value in values.items():
            setattr(existing, column, value)
    await session.flush()
    return existing


async def snapshot_all_projects(session: AsyncSession, now: datetime) -> dict[str, int]:
    """Snapshot every project for ``now``'s UTC day and prune old rows."""
    today = now.astimezone(UTC).date()
    project_ids = list(
        (await session.execute(select(Project.id).where(project_in_active_org()))).scalars().all()
    )
    written = failed = 0
    for project_id in project_ids:
        try:
            summary = await event_health_service.project_summary_for_snapshot(
                session, project_id, now
            )
            await upsert_snapshot(session, project_id, today, summary)
            await session.commit()
            written += 1
        except Exception:
            await session.rollback()
            failed += 1
            logger.exception("Health snapshot failed for project %s", project_id)
    cutoff = today - timedelta(days=SNAPSHOT_RETENTION_DAYS)
    pruned = await session.execute(
        delete(ProjectHealthSnapshot).where(ProjectHealthSnapshot.day < cutoff)
    )
    # A demo shows the warehouse's horizon, not a year: its older rows go with
    # the rest of its observed history (``demo_runtime``). Real projects keep
    # the full retention above.
    demo_cutoff = today - timedelta(days=settings.demo_warehouse_retention_days)
    pruned_demo = await session.execute(
        delete(ProjectHealthSnapshot).where(
            ProjectHealthSnapshot.day < demo_cutoff,
            ProjectHealthSnapshot.project_id.in_(
                select(Project.id).where(Project.is_demo.is_(True))
            ),
        )
    )
    await session.commit()
    return {
        "written": written,
        "failed": failed,
        "pruned": int(getattr(pruned, "rowcount", 0) or 0)
        + int(getattr(pruned_demo, "rowcount", 0) or 0),
    }


@worker_task(SNAPSHOT_PROJECT_HEALTH)
def snapshot_project_health() -> dict[str, int]:
    """Compute daily plan health snapshots for all active projects and prune old rows."""
    return run_in_worker_session(lambda session: snapshot_all_projects(session, datetime.now(UTC)))
