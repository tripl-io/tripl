"""Seed a demo project on the worker and fill its older history.

``POST /projects/demo`` commits a hidden ``seeding`` shell and enqueues
:func:`seed_demo_project`, which seeds the authored plan, runs the catalog scan,
and replays the latest two days of history before promoting the demo to
``ready``. :func:`fill_demo_history` then replays the remaining history in
bounded slices (:mod:`tripl.worker.demo.history`).

Both tasks are safe to claim again. The seed skips a project that is not
``seeding`` and restarts an interrupted build. The fill skips a demo that is not
``filling`` and resumes after the windows already replayed.
"""

from __future__ import annotations

import contextlib
import logging
import uuid

from tripl.context import bound_request_id
from tripl.jobs.catalog import FILL_DEMO_HISTORY, SEED_DEMO_PROJECT
from tripl.worker.db import run_in_worker_session
from tripl.worker.demo import history, provision
from tripl.worker.registry import worker_task

logger = logging.getLogger(__name__)


@worker_task(SEED_DEMO_PROJECT)
def seed_demo_project(project_id: str, request_id: str | None = None) -> str:
    """Seed one demo shell; returns ``ready``, ``failed``, ``cancelled`` or ``skipped``.

    ``request_id`` is the id of the request that created the shell, bound here
    so the seed's log lines correlate with it.
    """
    with bound_request_id(request_id) if request_id else contextlib.nullcontext():
        outcome = run_in_worker_session(
            lambda session: provision.finish_demo_provision(session, uuid.UUID(project_id))
        )
    logger.info("demo.provision.%s project_id=%s", outcome, project_id)
    return outcome


@worker_task(FILL_DEMO_HISTORY)
def fill_demo_history(project_id: str, request_id: str | None = None) -> str:
    """Replay remaining history for a ready demo in bounded slices.

    Returns ``complete``, ``continued`` (slice spent and next slice queued),
    ``failed``, ``busy`` (another fill holds the lock), or ``skipped``.
    """
    with bound_request_id(request_id) if request_id else contextlib.nullcontext():
        outcome = run_in_worker_session(
            lambda session: history.finish_demo_history(
                session, uuid.UUID(project_id), budget=history.FILL_SLICE
            )
        )
    logger.info("demo.history_fill.%s project_id=%s", outcome, project_id)
    return outcome
