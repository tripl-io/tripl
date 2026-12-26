"""Purge an organization marked ``deleting`` (F20 PR6, critique #26).

``DELETE /api/v1/orgs/{org}`` marks the row and queues this task; the work is
:func:`tripl.services.orgs.org_deletion_service.purge_organization`, run through
``run_in_worker_session`` like the other tasks that reuse async
services. Idempotent: a re-delivered or retried message finds the row gone (or
half-purged) and finishes the job. :func:`requeue_stranded_org_deletions` is the
hourly chaser for a purge that ran out of retries.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from tripl.jobs.catalog import PURGE_ORGANIZATION, REQUEUE_STRANDED_ORG_DELETIONS
from tripl.services.orgs import org_deletion_service
from tripl.worker.db import run_in_worker_session
from tripl.worker.registry import worker_task

logger = logging.getLogger(__name__)


@worker_task(PURGE_ORGANIZATION, bind=True)
def purge_organization(self: Any, org_id: str) -> dict[str, object]:
    try:
        purged = run_in_worker_session(
            lambda session: org_deletion_service.purge_organization(session, uuid.UUID(org_id))
        )
    except Exception as exc:
        logger.exception("organization purge failed for %s", org_id)
        # Backing off (1, 2, 4 min) gives a database blip or a concurrent delete
        # time to clear. After the last retry the chaser below takes over.
        raise self.retry(exc=exc, countdown=60 * 2**self.request.retries) from exc
    if purged is None:
        return {"purged": False}
    return {
        "purged": True,
        "slug": purged.slug,
        "projects": purged.projects,
        "blobs_deleted": purged.blobs_deleted,
        "blobs_failed": purged.blobs_failed,
    }


@worker_task(REQUEUE_STRANDED_ORG_DELETIONS)
def requeue_stranded_org_deletions() -> dict[str, object]:
    """Queue the purge again for ``deleting`` organizations no job is working on.

    Without it an organization whose purge ran out of retries would stay
    ``deleting`` for good: its slug taken, its data kept, and no way for its
    owner to retry, since it answers 404.
    """
    claimed = run_in_worker_session(org_deletion_service.requeue_stranded_deletions)
    queued = [str(org_id) for org_id in claimed]
    if queued:
        logger.warning("re-queued stranded organization purges: %s", ", ".join(queued))
    return {"requeued": queued}
