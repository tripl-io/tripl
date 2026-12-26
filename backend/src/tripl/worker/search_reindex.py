from __future__ import annotations

import asyncio
import logging
import uuid

from sqlalchemy.orm import Session

from tripl.core.plan_scope import main_branch_id
from tripl.models.project import Project
from tripl.services.search.search_service import reindex_project_branch
from tripl.worker.db import run_in_worker_session

logger = logging.getLogger(__name__)


def reindex_main_branch_from_worker(session: Session, project_id: uuid.UUID) -> None:
    """Rebuild the project's MAIN branch index, as every scan and collection does.

    This is the path that makes main self-healing: because it runs after each
    catalog refresh, a change to how documents are BUILT reaches main within the
    hour without anybody asking for it. Working branches have no equivalent
    trigger, which is what :func:`reindex_branch_from_worker` and the staleness
    sweep in ``worker/tasks/search.py`` exist to cover.
    """
    branch_id = main_branch_id(session, project_id)
    if branch_id is None:
        return
    reindex_branch_from_worker(session, project_id, branch_id)


def reindex_branch_from_worker(
    session: Session, project_id: uuid.UUID, branch_id: uuid.UUID
) -> None:
    bind = session.bind
    if bind is None or bind.dialect.name != "postgresql":
        return

    project = session.get(Project, project_id)
    if project is None:
        return

    slug = project.slug

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        # Called from sync code an event loop is driving (demo provisioning runs
        # the scan and the collection through ``AsyncSession.run_sync``): a
        # nested ``asyncio.run`` cannot start there, and that caller reindexes
        # on its own session once the pipeline is done.
        logger.debug("Skipping worker reindex inside a running event loop (project %s)", slug)
        return
    try:
        run_in_worker_session(
            lambda async_session: reindex_project_branch(
                async_session, project_id=project_id, branch_id=branch_id, slug=slug
            )
        )
    except Exception:
        logger.exception(
            "Failed to reindex search documents for project %s branch %s",
            project_id,
            branch_id,
        )
