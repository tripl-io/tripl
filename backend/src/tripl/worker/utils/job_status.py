"""Who is allowed to close a ``ScanJob``, and how a running worker finds out.

Lives in ``worker.utils`` rather than in ``worker.tasks.metrics._helpers``
because both the scan tasks and ``collect_metrics`` need it, and importing a
metrics task module from ``worker.tasks.scan`` would drag the whole
``collect_metrics`` task graph into that module's import path — the same
reasoning that put ``event_types`` and ``reserved_columns`` in this package.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.models.scan_job import ScanJob, ScanJobStatus

# Statuses from which a job never runs again, and which a finishing run must
# never overwrite. ``running`` is deliberately NOT here: a job re-claimed after
# a lost lease legitimately re-enters its OWN running job. Terminal
# means somebody else already closed the row — the user cancelled it, the stale
# reaper stamped it failed, or its ``completed`` outcome was lost — and re-running it
# would redo the work and, worse, overwrite that verdict.
TERMINAL_SCAN_JOB_STATUSES = (
    ScanJobStatus.completed.value,
    ScanJobStatus.failed.value,
    ScanJobStatus.cancelled.value,
)


def read_job_status(session: Session, job_id: uuid.UUID) -> str | None:
    """Read ``ScanJob.status`` directly from the database.

    Worker sessions use ``expire_on_commit=False`` (``jobs.db``), so an
    in-memory ``job.status`` attribute misses cancels or reaps from other sessions.
    """
    return session.execute(select(ScanJob.status).where(ScanJob.id == job_id)).scalar()


def closed_by_someone_else(session: Session, job_id: uuid.UUID) -> str | None:
    """Return the terminal status another writer stamped on the job, or ``None``.

    Call immediately before a closing write. Reads only ``status`` and assigns
    nothing back so stale attributes do not overwrite the closing writer's fields.
    Not a lock: a cancel between this SELECT and the caller's commit still loses.
    """
    current = read_job_status(session, job_id)
    if current is not None and current in TERMINAL_SCAN_JOB_STATUSES:
        return str(current)
    return None


def job_is_cancelled(session: Session, job_id: uuid.UUID) -> bool:
    """Return ``True`` when the user has cancelled this job.

    Narrower than :func:`closed_by_someone_else` for mid-run checkpoints: only a
    cancel discards in-progress work, and the stale reaper's 75-minute threshold
    exceeds the default 60-minute hard ``time_limit``.
    """
    return read_job_status(session, job_id) == ScanJobStatus.cancelled.value
