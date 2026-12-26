"""Seed a demo project on the worker (phase 2 of demo provisioning).

``POST /projects/demo`` commits a hidden ``seeding`` shell and returns at once;
this task seeds it and promotes it to ``ready`` (or marks it ``failed``) through
:func:`tripl.services.demo_service.finish_demo_provision`: the authored plan,
then tripl's own catalog scan and a 23-day metrics replay over the demo
warehouse, run here, synchronously, in stages the shell reports as it goes. The
seed is written on the async services, so the task bridges into them with a
throwaway async engine per run; the scan and the replay run on that session's
sync facade.

Idempotent: a re-claimed job, or one whose shell a cancel already removed,
finds no seeding shell and does nothing; one whose worker died mid-build finds
the shell part-built and starts it over.

The seed replays the last two days of history; :func:`fill_demo_history`,
queued once the demo is ready, replays the rest
(:mod:`tripl.services.demo_history_service`).
"""

from __future__ import annotations

import contextlib
import logging
import uuid

from tripl.jobs.catalog import FILL_DEMO_HISTORY, SEED_DEMO_PROJECT
from tripl.middleware.request_id import bound_request_id
from tripl.services import demo_history_service, demo_service
from tripl.worker.db import run_in_worker_session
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
            lambda session: demo_service.finish_demo_provision(session, uuid.UUID(project_id))
        )
    logger.info("demo.provision.%s project_id=%s", outcome, project_id)
    return outcome


@worker_task(FILL_DEMO_HISTORY)
def fill_demo_history(project_id: str, request_id: str | None = None) -> str:
    """Fill a ready demo's history.

    Returns ``complete``, ``continued``, ``failed``, ``busy`` or ``skipped``.
    ``continued``: this task's slice is spent and the rest is queued behind
    whatever waits for the worker (:data:`demo_history_service.FILL_SLICE`).
    ``busy``: another task of the same fill holds its lock and goes on.
    """
    with bound_request_id(request_id) if request_id else contextlib.nullcontext():
        outcome = run_in_worker_session(
            lambda session: demo_history_service.finish_demo_history(
                session, uuid.UUID(project_id), budget=demo_history_service.FILL_SLICE
            )
        )
    logger.info("demo.history_fill.%s project_id=%s", outcome, project_id)
    return outcome
