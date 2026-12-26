"""Every trigger stores its job row and the queued task together, or neither."""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.anomaly_settings_dry_run_job import AnomalySettingsDryRunJob
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_dry_run_job import ScanDryRunJob
from tripl.models.scan_job import ScanJob
from tripl.models.scan_preview_job import ScanPreviewJob
from tripl.models.worker_queue import WorkerJob
from tripl.schemas.anomaly_settings_dry_run import AnomalySettingsDryRunRequest
from tripl.schemas.scan_config import (
    ScanConfigPreviewRequest,
    ScanDryRunRequest,
    ScanMetricsReplayRequest,
)
from tripl.services.scans import scan_service
from tripl.services.signals import anomaly_settings_dry_run_service
from tripl.tests._anomaly_dry_run_api_support import make_project
from tripl.tests.conftest import TestSessionLocal

SLUG = "job-start"


def _run(session: AsyncSession, config: ScanConfig) -> Awaitable[Any]:
    return scan_service.trigger_scan(session, SLUG, config.id)


def _apply_groups(session: AsyncSession, config: ScanConfig) -> Awaitable[Any]:
    return scan_service.trigger_event_groups_apply(session, SLUG, config.id)


def _replay(session: AsyncSession, config: ScanConfig) -> Awaitable[Any]:
    end = datetime.now(UTC) - timedelta(days=1)
    window = ScanMetricsReplayRequest(time_from=end - timedelta(hours=2), time_to=end)
    return scan_service.trigger_metrics_replay(session, SLUG, config.id, window)


def _preview(session: AsyncSession, config: ScanConfig) -> Awaitable[Any]:
    draft = ScanConfigPreviewRequest(data_source_id=config.data_source_id, base_query="SELECT 1")
    return scan_service.trigger_preview(session, SLUG, draft)


def _dry_run(session: AsyncSession, config: ScanConfig) -> Awaitable[Any]:
    return scan_service.trigger_dry_run(session, SLUG, ScanDryRunRequest(scan_config_id=config.id))


def _detector_dry_run(session: AsyncSession, _config: ScanConfig) -> Awaitable[Any]:
    return anomaly_settings_dry_run_service.start_dry_run(
        session,
        SLUG,
        AnomalySettingsDryRunRequest.model_validate({"draft": {"sigma_threshold": 6.0}}),
        requested_by=None,
    )


TRIGGERS = [
    pytest.param(_run, ScanJob, id="scan"),
    pytest.param(_apply_groups, ScanJob, id="event-groups"),
    pytest.param(_replay, ScanJob, id="metrics-replay"),
    pytest.param(_preview, ScanPreviewJob, id="preview"),
    pytest.param(_dry_run, ScanDryRunJob, id="dry-run"),
    pytest.param(_detector_dry_run, AnomalySettingsDryRunJob, id="detector-dry-run"),
]
Trigger = Callable[[AsyncSession, ScanConfig], Awaitable[Any]]


async def _config(client: AsyncClient) -> ScanConfig:
    await make_project(client, SLUG)
    async with TestSessionLocal() as session:
        config = (await session.scalars(select(ScanConfig))).one()
        config.event_group_rules = [{"name": "g"}]
        await session.commit()
        return config


@asynccontextmanager
async def _queue_refuses_jobs() -> AsyncIterator[None]:
    async with TestSessionLocal() as session:
        await session.execute(
            text(
                "CREATE TRIGGER refuse_jobs BEFORE INSERT ON worker_jobs "
                "BEGIN SELECT RAISE(ABORT, 'queue refuses jobs'); END"
            )
        )
        await session.commit()
    try:
        yield
    finally:
        async with TestSessionLocal() as session:
            await session.execute(text("DROP TRIGGER refuse_jobs"))
            await session.commit()


@pytest.mark.parametrize(("trigger", "model"), TRIGGERS)
async def test_the_job_row_and_its_task_are_stored_together(
    client: AsyncClient, trigger: Trigger, model: type[Any]
) -> None:
    config = await _config(client)

    async with TestSessionLocal() as session:
        job_id: uuid.UUID = (await trigger(session, config)).id

    async with TestSessionLocal() as session:
        job = await session.get(model, job_id)
        assert job is not None
        assert job.status == "pending"
        queued = (
            await session.scalars(
                select(WorkerJob).where(
                    WorkerJob.organization_id
                    == select(Project.organization_id)
                    .where(Project.id == config.project_id)
                    .scalar_subquery()
                )
            )
        ).all()
        mine = [row for row in queued if str(job_id) in row.args_json]
        assert len(mine) == 1
        if isinstance(job, ScanJob):
            assert job.celery_task_id == str(mine[0].id)


@pytest.mark.parametrize(("trigger", "model"), TRIGGERS)
async def test_a_refused_task_raises_and_leaves_no_job(
    client: AsyncClient, trigger: Trigger, model: type[Any]
) -> None:
    config = await _config(client)

    async with _queue_refuses_jobs(), TestSessionLocal() as session:
        with pytest.raises(IntegrityError, match="queue refuses jobs"):
            await trigger(session, config)

    async with TestSessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(model)) == 0
        # Nothing is left that would refuse the next try as "already running".
        assert (await trigger(session, config)).status == "pending"
