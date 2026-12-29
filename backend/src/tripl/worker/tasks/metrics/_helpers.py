"""Small shared helpers for the metrics task package.

Keeps timestamp math, the sync-session factory, the adapter builder, and the
"stale active scan job" guard out of the main task module so the entrypoints
(`collect_metrics`, `check_metrics_due`) can stay focused on orchestration.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.config import settings
from tripl.core.bucketing import to_utc
from tripl.core.collection_schedule import STALE_ACTIVE_SCAN_JOB_TIMEOUT
from tripl.jobs.db import _get_sync_session
from tripl.models.data_source import DataSource, DBType
from tripl.models.domain_enums import DemoHistoryStatus, ProjectGenerationStatus
from tripl.models.project import Project
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.worker.db import _build_adapter
from tripl.worker.tasks._demo_pause import is_demo_paused

__all__ = [
    "ACTIVE_SCAN_JOB_STATUSES",
    "MAX_BREAKDOWN_VALUE_LENGTH",
    "_build_adapter",
    "_demo_projects_held",
    "_fail_stale_active_scan_job",
    "_get_active_scan_job",
    "_get_active_scan_jobs",
    "_get_scan_job_activity_at",
    "_get_sync_session",
]

logger = logging.getLogger(__name__)

ACTIVE_SCAN_JOB_STATUSES = (
    ScanJobStatus.pending.value,
    ScanJobStatus.running.value,
)
MAX_BREAKDOWN_VALUE_LENGTH = 500


def _get_active_scan_job(session: Session, scan_config_id: uuid.UUID) -> ScanJob | None:
    """Return the newest pending/running job for a scan config, if any."""
    return session.execute(
        select(ScanJob)
        .where(
            ScanJob.scan_config_id == scan_config_id,
            ScanJob.status.in_(ACTIVE_SCAN_JOB_STATUSES),
        )
        .order_by(ScanJob.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def _get_active_scan_jobs(session: Session, scan_config_id: uuid.UUID) -> list[ScanJob]:
    """Return all pending/running jobs for a scan config, oldest first.

    Do not limit this to one row: the dispatcher must check every active job, or a
    stuck ``running`` job hides behind a newer ``pending`` one and is never reaped.
    """
    return list(
        session.execute(
            select(ScanJob)
            .where(
                ScanJob.scan_config_id == scan_config_id,
                ScanJob.status.in_(ACTIVE_SCAN_JOB_STATUSES),
            )
            .order_by(ScanJob.created_at.asc())
        )
        .scalars()
        .all()
    )


def _get_scan_job_activity_at(job: ScanJob) -> datetime:
    activity_times = [
        to_utc(dt) for dt in (job.created_at, job.started_at, job.updated_at) if dt is not None
    ]
    return max(activity_times)


def _fail_stale_active_scan_job(
    session: Session,
    job: ScanJob,
    *,
    now: datetime,
    scan_name: str,
) -> bool:
    activity_at = _get_scan_job_activity_at(job)
    if now - activity_at < STALE_ACTIVE_SCAN_JOB_TIMEOUT:
        return False

    logger.warning(
        "Marking stale active job %s for %r as failed; status=%s, last_activity=%s",
        job.id,
        scan_name,
        job.status,
        activity_at.isoformat(),
    )
    job.status = ScanJobStatus.failed.value
    job.completed_at = now
    job.error_message = (
        "Marked failed by scheduler after "
        f"{int(STALE_ACTIVE_SCAN_JOB_TIMEOUT.total_seconds() // 60)} minutes without progress"
    )
    session.commit()
    return True


def _demo_projects_held(
    session: Session, project_ids: set[uuid.UUID], *, now: datetime
) -> set[uuid.UUID]:
    """Return demo project IDs neither dispatcher nor sweep should run on this tick.

    Holds all demos when ``DEMO_RUNTIME_ENABLED`` is off, plus demos still
    seeding or filling history, paused demos, and legacy ``synthetic`` demos.
    """
    if not project_ids:
        return set()
    rows = session.execute(
        select(
            Project.id,
            Project.generation_status,
            Project.demo_history_status,
            Project.demo_seeded_at,
            Project.demo_last_accessed_at,
        ).where(Project.id.in_(project_ids), Project.is_demo.is_(True))
    ).all()
    if not rows:
        return set()
    if not settings.demo_runtime_enabled:
        return {row[0] for row in rows}
    legacy = set(
        session.scalars(
            select(DataSource.project_id).where(
                DataSource.project_id.in_([row[0] for row in rows]),
                DataSource.db_type == DBType.synthetic,
            )
        )
    )
    return {
        project_id
        for project_id, status, history, seeded_at, last_accessed in rows
        if status != ProjectGenerationStatus.ready.value
        or history == DemoHistoryStatus.filling.value
        or project_id in legacy
        or is_demo_paused(seeded_at, last_accessed, now)
    }
