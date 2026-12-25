"""Detector settings dry run: start, read, page and cancel (tripl-1m41, v1).

Scores the last 1, 2 or 4 weeks once, as of now, under the saved settings and
under a draft, in a worker task (``worker.tasks.metrics.dry_run``), and keeps the
signals that differ on an ``AnomalySettingsDryRunJob`` row. Nothing is saved: the
draft only ever lives on that row, and the checks it passes are the ones a real
save runs (``project_anomaly_settings_service.validate_patch``).
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.anomaly_scope_override import AnomalyScopeOverride
from tripl.models.anomaly_settings_dry_run_job import AnomalySettingsDryRunJob
from tripl.models.domain_enums import AnomalyDryRunStatus, MetricScopeType
from tripl.models.scan_config import ScanConfig
from tripl.schemas.anomaly_settings_dry_run import (
    AnomalySettingsDryRunJobResponse,
    AnomalySettingsDryRunRequest,
    AnomalySettingsDryRunSignal,
    AnomalySettingsDryRunSignalPage,
    AnomalySettingsDryRunSummary,
    DryRunChange,
    DryRunKnobs,
    DryRunVerdictFilter,
)
from tripl.services import project_anomaly_settings_service as settings_service
from tripl.services import signal_verdict_report_service
from tripl.services._alerting_cursors import decode_dry_run_cursor, encode_dry_run_cursor
from tripl.services.project_lookup import resolve_project_id
from tripl.worker.queue import enqueue_in_tx

NOT_FOUND_DETAIL = "Dry run not found"
_ACTIVE = (AnomalyDryRunStatus.pending.value, AnomalyDryRunStatus.running.value)


async def overrides_fingerprint(session: AsyncSession, project_id: uuid.UUID) -> str:
    """A hash of the project's stored per-scope overrides, to tell when they moved."""
    rows = (
        await session.execute(
            select(
                AnomalyScopeOverride.scan_config_id,
                AnomalyScopeOverride.scope_type,
                AnomalyScopeOverride.scope_ref,
                AnomalyScopeOverride.sigma_threshold,
                AnomalyScopeOverride.min_expected_count,
            ).where(AnomalyScopeOverride.project_id == project_id)
        )
    ).all()
    parts = sorted(
        f"{config_id}|{scope_type}|{scope_ref}|{sigma}|{minimum}"
        for config_id, scope_type, scope_ref, sigma, minimum in rows
    )
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def _unprocessable(detail: str) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


async def start_dry_run(
    session: AsyncSession,
    slug: str,
    data: AnomalySettingsDryRunRequest,
    *,
    requested_by: uuid.UUID | None,
) -> AnomalySettingsDryRunJob:
    """Validate the draft, snapshot both sides and queue the scoring task."""
    project_id = await resolve_project_id(session, slug)
    saved = await settings_service.saved_settings(session, project_id)
    if not saved.anomaly_detection_enabled:
        raise _unprocessable(
            "Anomaly detection is off for this project, so there is nothing to compare. "
            "Turn it on first."
        )
    scans = await session.scalar(
        select(func.count())
        .select_from(ScanConfig)
        .where(ScanConfig.project_id == project_id, ScanConfig.interval.is_not(None))
    )
    if not scans:
        raise _unprocessable(
            "The project has no scan with an interval, so there is no data to score."
        )

    patch = data.draft.model_dump(exclude_none=True)
    settings_service.validate_patch(patch, saved)
    saved_knobs = settings_service.knobs_of(saved)
    draft_knobs = settings_service.merged_knobs(saved, patch)
    if draft_knobs == saved_knobs and not data.ignore_overrides:
        raise _unprocessable(
            "The draft matches the saved settings. Change a setting, or ignore the "
            "per-scope overrides, to preview a difference."
        )

    # Two simultaneous requests must not both pass the check below: serialise them
    # per project until the insert commits. SQLite (tests) has no advisory locks.
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"anomaly_dry_run:{project_id}"},
        )
    running = await session.scalar(
        select(AnomalySettingsDryRunJob)
        .where(
            AnomalySettingsDryRunJob.project_id == project_id,
            AnomalySettingsDryRunJob.status.in_(_ACTIVE),
        )
        .order_by(AnomalySettingsDryRunJob.created_at)
        .limit(1)
    )
    if running is not None:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "A preview is already running for this project.",
                "job_id": str(running.id),
            },
        )

    from tripl.models.project import Project
    from tripl.worker.tasks.metrics.dry_run import run_anomaly_settings_dry_run

    org_id = await session.scalar(select(Project.organization_id).where(Project.id == project_id))
    now = datetime.now(UTC)
    job = AnomalySettingsDryRunJob(
        project_id=project_id,
        requested_by=requested_by,
        ignore_overrides=data.ignore_overrides,
        weeks=data.weeks,
        window_start=now - timedelta(weeks=data.weeks),
        window_end=now,
        saved_settings=saved_knobs,
        draft_settings=draft_knobs,
        overrides_fingerprint=await overrides_fingerprint(session, project_id),
        status=AnomalyDryRunStatus.pending.value,
    )
    session.add(job)
    await session.flush()
    try:
        await enqueue_in_tx(
            session,
            run_anomaly_settings_dry_run,
            str(job.id),
            organization_id=org_id,
        )
    except Exception:  # noqa: BLE001
        job.status = AnomalyDryRunStatus.failed.value
        job.completed_at = datetime.now(UTC)
        job.error_message = "Failed to dispatch task to worker (broker unavailable)"
        await session.commit()
        await session.refresh(job)
        return job
    await session.commit()
    await session.refresh(job)
    return job


async def _get_job(
    session: AsyncSession, slug: str, job_id: uuid.UUID
) -> tuple[uuid.UUID, AnomalySettingsDryRunJob]:
    project_id = await resolve_project_id(session, slug)
    job = await session.scalar(
        select(AnomalySettingsDryRunJob)
        .where(
            AnomalySettingsDryRunJob.id == job_id,
            AnomalySettingsDryRunJob.project_id == project_id,
        )
        .execution_options(populate_existing=True)
    )
    if job is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)
    return project_id, job


async def _queue_position(session: AsyncSession, job: AnomalySettingsDryRunJob) -> int:
    """Pending or running jobs ahead of a pending one, across the instance."""
    if job.status != AnomalyDryRunStatus.pending.value:
        return 0
    return int(
        await session.scalar(
            select(func.count())
            .select_from(AnomalySettingsDryRunJob)
            .where(
                AnomalySettingsDryRunJob.status.in_(_ACTIVE),
                AnomalySettingsDryRunJob.id != job.id,
                or_(
                    AnomalySettingsDryRunJob.status == AnomalyDryRunStatus.running.value,
                    AnomalySettingsDryRunJob.created_at < job.created_at,
                    and_(
                        AnomalySettingsDryRunJob.created_at == job.created_at,
                        AnomalySettingsDryRunJob.id < job.id,
                    ),
                ),
            )
        )
        or 0
    )


async def _is_stale(
    session: AsyncSession, project_id: uuid.UUID, job: AnomalySettingsDryRunJob
) -> bool:
    """Whether the settings or overrides moved since the job snapshotted them."""
    current = settings_service.knobs_of(await settings_service.saved_settings(session, project_id))
    if current != job.saved_settings:
        return True
    if job.ignore_overrides:
        return False
    return await overrides_fingerprint(session, project_id) != job.overrides_fingerprint


async def job_response(
    session: AsyncSession, project_id: uuid.UUID, job: AnomalySettingsDryRunJob
) -> AnomalySettingsDryRunJobResponse:
    return AnomalySettingsDryRunJobResponse(
        id=job.id,
        project_id=job.project_id,
        status=AnomalyDryRunStatus(job.status),
        weeks=job.weeks,
        ignore_overrides=job.ignore_overrides,
        window_start=job.window_start,
        window_end=job.window_end,
        saved_settings=DryRunKnobs.model_validate(job.saved_settings),
        draft_settings=DryRunKnobs.model_validate(job.draft_settings),
        scopes_total=job.scopes_total,
        scopes_done=job.scopes_done,
        cancel_requested=job.cancel_requested,
        queue_position=await _queue_position(session, job),
        stale=await _is_stale(session, project_id, job),
        created_at=job.created_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
        result_summary=(
            AnomalySettingsDryRunSummary.model_validate(job.result_summary)
            if job.result_summary
            else None
        ),
        error_message=job.error_message,
    )


async def get_dry_run(
    session: AsyncSession, slug: str, job_id: uuid.UUID
) -> AnomalySettingsDryRunJobResponse:
    project_id, job = await _get_job(session, slug, job_id)
    return await job_response(session, project_id, job)


async def cancel_dry_run(
    session: AsyncSession, slug: str, job_id: uuid.UUID
) -> AnomalySettingsDryRunJobResponse:
    """Cancel a waiting job at once, or ask a running one to stop between scopes.

    A finished job is returned as it is.
    """
    project_id, job = await _get_job(session, slug, job_id)
    now = datetime.now(UTC)
    waiting = await session.execute(
        update(AnomalySettingsDryRunJob)
        .where(
            AnomalySettingsDryRunJob.id == job.id,
            AnomalySettingsDryRunJob.status == AnomalyDryRunStatus.pending.value,
        )
        .values(
            status=AnomalyDryRunStatus.cancelled.value,
            cancel_requested=True,
            completed_at=now,
        )
    )
    if not waiting.rowcount:  # type: ignore[attr-defined]
        await session.execute(
            update(AnomalySettingsDryRunJob)
            .where(
                AnomalySettingsDryRunJob.id == job.id,
                AnomalySettingsDryRunJob.status == AnomalyDryRunStatus.running.value,
            )
            .values(cancel_requested=True)
        )
    await session.commit()
    _, job = await _get_job(session, slug, job_id)
    return await job_response(session, project_id, job)


async def list_signals(
    session: AsyncSession,
    slug: str,
    job_id: uuid.UUID,
    *,
    change: DryRunChange | None = None,
    verdict: DryRunVerdictFilter | None = None,
    scope_type: MetricScopeType | None = None,
    planned: bool | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> AnomalySettingsDryRunSignalPage:
    """The signals that differ, newest bucket first, filtered and paged.

    The list is fixed once the run ends, so the cursor is a position in the
    filtered list. A run that has not finished has none yet.
    """
    project_id, job = await _get_job(session, slug, job_id)
    start = decode_dry_run_cursor(cursor) if cursor is not None else 0
    rows: list[dict[str, Any]] = [dict(row) for row in (job.signals or [])]
    if change is not None:
        rows = [row for row in rows if row["change"] == change]
    if verdict is not None:
        wanted = None if verdict == "none" else verdict
        rows = [row for row in rows if row.get("verdict") == wanted]
    if scope_type is not None:
        rows = [row for row in rows if row["scope_type"] == scope_type.value]
    if planned is not None:
        rows = [row for row in rows if bool(row["planned"]) is planned]
    page = rows[start : start + limit]
    names = await signal_verdict_report_service.scope_names(
        session, project_id, {(str(row["scope_type"]), str(row["scope_ref"])) for row in page}
    )
    items = [
        AnomalySettingsDryRunSignal(
            change=row["change"],
            scan_config_id=uuid.UUID(row["scan_config_id"]) if row.get("scan_config_id") else None,
            scope_type=MetricScopeType(row["scope_type"]),
            scope_ref=row["scope_ref"],
            scope_name=names.get((str(row["scope_type"]), str(row["scope_ref"]))),
            bucket=datetime.fromisoformat(row["bucket"]),
            direction=row["direction"],
            actual_count=row["actual_count"],
            expected_count=row["expected_count"],
            z_score=row["z_score"],
            detector_kind=row["detector_kind"],
            planned=bool(row["planned"]),
            planned_event_id=(
                uuid.UUID(row["planned_event_id"]) if row.get("planned_event_id") else None
            ),
            verdict=row.get("verdict"),
        )
        for row in page
    ]
    more = start + limit < len(rows)
    return AnomalySettingsDryRunSignalPage(
        items=items,
        total=len(rows),
        next_cursor=encode_dry_run_cursor(start + limit) if more else None,
    )
