"""Queue the worker task behind a job row, in the transaction that creates the row."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.jobs.queue import enqueue_in_tx
from tripl.jobs.spec import TaskSpec
from tripl.models.anomaly_settings_dry_run_job import AnomalySettingsDryRunJob
from tripl.models.project import Project
from tripl.models.scan_dry_run_job import ScanDryRunJob
from tripl.models.scan_job import ScanJob
from tripl.models.scan_preview_job import ScanPreviewJob


async def start_job[Job: (ScanJob, ScanPreviewJob, ScanDryRunJob, AnomalySettingsDryRunJob)](
    session: AsyncSession, job: Job, task: TaskSpec, *args: str, project_id: uuid.UUID
) -> Job:
    """Store ``job`` with its queued task and commit; a failed insert leaves neither.

    ``args`` name the job, so the caller builds it with an explicit ``id``.
    """
    session.add(job)
    enqueued = await enqueue_in_tx(
        session,
        task,
        *args,
        organization_id=await session.scalar(
            select(Project.organization_id).where(Project.id == project_id)
        ),
    )
    if isinstance(job, ScanJob):
        job.celery_task_id = enqueued.id
    await session.commit()
    await session.refresh(job)
    return job
