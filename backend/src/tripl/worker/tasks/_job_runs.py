"""The life of a job row around its work: start, cancel, close-out and failure.

``run_scan_job`` serves the ``ScanJob`` tasks, whose job can be stopped or reaped
and whose changes the UI follows. ``run_draft_job`` serves the preview and the dry
run, which only compute a payload.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from prometheus_client import Counter
from sqlalchemy.orm import Session

from tripl import realtime
from tripl.jobs.db import _get_sync_session
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_dry_run_job import ScanDryRunJob
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.models.scan_preview_job import ScanPreviewJob
from tripl.worker.tasks._errors import user_facing_error
from tripl.worker.utils.job_status import (
    TERMINAL_SCAN_JOB_STATUSES,
    closed_by_someone_else,
    job_is_cancelled,
)

logger = logging.getLogger(__name__)


class _Cancelled(Exception):
    """The user stopped the job before its work was committed."""


def mark_running(session: Session, job: ScanJob | ScanPreviewJob | ScanDryRunJob) -> None:
    job.status = ScanJobStatus.running.value
    job.started_at = datetime.now(UTC)
    session.commit()


def commit_unless_cancelled(session: Session, job: ScanJob) -> None:
    """Commit the work of a scan job, or discard it all if the user stopped the job.

    The LAST moment at which a stop is still FREE: everything the run did is
    pending in this session, so the rollback is a real undo. That holds only
    while no step before this call commits.
    """
    if job_is_cancelled(session, job.id):
        session.rollback()
        raise _Cancelled
    session.commit()


def publish_scan_job_event(session: Session, scan_config_id: str, job_id: str, status: str) -> None:
    """Emit ``scan_job.updated`` on the project channel AFTER the status commit.

    Best-effort + no-op when Redis is off; a realtime failure must never fail the
    scan. The ScanConfig is already in the session identity map, so slug lookup is
    a cheap cached read.
    """
    config = session.get(ScanConfig, uuid.UUID(scan_config_id))
    if config is None:
        return
    project = session.get(Project, config.project_id)
    if project is None:
        return
    realtime.publish_project_event(
        project.id,
        project.slug,
        realtime.EVENT_SCAN_JOB_UPDATED,
        {"scan_config_id": scan_config_id, "job_id": job_id, "status": status},
    )


def _skip_terminal_job(
    task_name: str, job_id: str, status: str, scan_config_id: str
) -> dict[str, object]:
    """The return value for a job somebody else already closed before start.

    Same shape and same split as ``collect_metrics``: a user cancel is an
    expected outcome and reports ``cancelled``; a ``failed`` the stale reaper
    stamped, or a ``completed`` whose outcome the queue never recorded, is a
    re-claim worth a warning and reports ``skipped``.
    """
    if status == ScanJobStatus.cancelled.value:
        logger.info("%s %s was cancelled before start; skipping", task_name, job_id)
        return {"cancelled": True, "job_status": status, "scan_config_id": scan_config_id}
    logger.warning("%s %s is already %s before start; skipping", task_name, job_id, status)
    return {"skipped": True, "job_status": status, "scan_config_id": scan_config_id}


def _close(
    job: ScanJob | ScanPreviewJob | ScanDryRunJob,
    status: ScanJobStatus,
    error: Exception | None = None,
) -> None:
    job.status = status.value
    job.completed_at = datetime.now(UTC)
    if error is not None:
        job.error_message = user_facing_error(error)


def _close_unless_closed(
    session: Session,
    job: ScanJob,
    status: ScanJobStatus,
    task_name: str,
    error: Exception | None = None,
) -> str:
    """Close the job, unless somebody closed it while it ran; returns the row's status.

    A row somebody already closed keeps the status, ``completed_at`` and message
    its closer wrote: a user who pressed Stop must not see a completed run, nor
    the error the stop itself provoked, in place of their own cancellation.
    """
    closed_status = closed_by_someone_else(session, job.id)
    if closed_status is not None:
        logger.warning(
            "%s %s ended as %s but the job is already %s; leaving that status in place",
            task_name,
            job.id,
            status.value,
            closed_status,
        )
        return closed_status
    _close(job, status, error)
    return status.value


def run_scan_job(
    session: Session,
    scan_config_id: str,
    job_id: str,
    body: Callable[[Session, ScanConfig, ScanJob], dict[str, object]],
    *,
    task_name: str,
    task_id: str | None,
    runs_total: Counter | None = None,
) -> dict[str, object]:
    """Run ``body`` as the job and close the job with what became of it.

    ``body`` checks its input, calls :func:`mark_running`, commits its work with
    :func:`commit_unless_cancelled` and returns the job's ``result_summary``.
    The summary is recorded even when a stop landed after that commit: the
    work is durable, only the verdict belongs to the closer. ``task_id`` lets
    ``cancel_scan_job`` cancel the queued job; ``runs_total`` counts final statuses.
    """

    def count(status: str) -> None:
        if runs_total is not None:
            runs_total.labels(status=status).inc()

    try:
        job = session.get(ScanJob, uuid.UUID(job_id))
        if job is None:
            msg = f"ScanJob {job_id} not found"
            raise ValueError(msg)
        # A job can reach a terminal state while it waits in the queue, and a lost
        # lease gets a finished one re-claimed. Running it again would redo the
        # work, overwrite the first verdict and leave a ``running`` row that
        # ``_reject_if_already_running`` answers 409 for. No re-read is needed:
        # this is the session's first look at the row.
        if job.status in TERMINAL_SCAN_JOB_STATUSES:
            return _skip_terminal_job(task_name, job_id, job.status, scan_config_id)

        config = session.get(ScanConfig, uuid.UUID(scan_config_id))
        if config is None:
            msg = f"ScanConfig {scan_config_id} not found"
            raise ValueError(msg)

        job.celery_task_id = task_id
        summary = body(session, config, job)

        final_status = _close_unless_closed(session, job, ScanJobStatus.completed, task_name)
        job.result_summary = summary
        session.commit()
        count(final_status)
        publish_scan_job_event(session, scan_config_id, job_id, final_status)
        return summary
    except _Cancelled:
        logger.info("%s for %s cancelled mid-run; discarding its work", task_name, scan_config_id)
        count(ScanJobStatus.cancelled.value)
        return {"cancelled": True, "scan_config_id": scan_config_id}
    except Exception as e:
        logger.exception("%s %s failed", task_name, job_id)
        session.rollback()
        final_status = ScanJobStatus.failed.value
        try:
            job = session.get(ScanJob, uuid.UUID(job_id))
            if job:
                final_status = _close_unless_closed(
                    session, job, ScanJobStatus.failed, task_name, e
                )
                session.commit()
                publish_scan_job_event(session, scan_config_id, job_id, final_status)
        except Exception:
            logger.exception("Failed to update job status after error")
        count(final_status)
        raise


def run_draft_job[Job: (ScanPreviewJob, ScanDryRunJob)](
    model: type[Job], job_id: str, body: Callable[[Session, Job], dict[str, object]]
) -> dict[str, object]:
    """Store what ``body`` computes for the job; ``body`` calls :func:`mark_running`."""
    session = _get_sync_session()
    try:
        job = session.get(model, uuid.UUID(job_id))
        if job is None:
            msg = f"{model.__name__} {job_id} not found"
            raise ValueError(msg)
        payload = body(session, job)
        _close(job, ScanJobStatus.completed)
        job.result_summary = payload
        session.commit()
        return payload
    except Exception as e:
        logger.exception("%s %s failed", model.__name__, job_id)
        session.rollback()
        try:
            job = session.get(model, uuid.UUID(job_id))
            if job:
                _close(job, ScanJobStatus.failed, e)
                session.commit()
        except Exception:
            logger.exception("Failed to update %s status after error", model.__name__)
        raise
    finally:
        session.close()
