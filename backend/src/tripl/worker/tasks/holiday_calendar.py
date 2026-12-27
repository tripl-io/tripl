"""Nightly refresh of every project's holiday calendar.

A calendar covers last year, this year and next year, so the first run of a new
year adds the year after it. A project whose country was cleared loses its
leftover holiday rows here too.
"""

from __future__ import annotations

import logging

from tripl.jobs.catalog import SYNC_HOLIDAY_CALENDARS
from tripl.jobs.db import _get_sync_session
from tripl.services.signals.holiday_calendar import projects_with_a_calendar, sync_project_holidays
from tripl.worker.registry import worker_task

logger = logging.getLogger(__name__)


@worker_task(SYNC_HOLIDAY_CALENDARS)
def sync_holiday_calendars() -> dict[str, int]:
    """Refresh holiday rows for projects with a country set or holiday rows left over."""
    changed = 0
    with _get_sync_session() as session:
        project_ids = projects_with_a_calendar(session)
        for project_id in project_ids:
            try:
                if sync_project_holidays(session, project_id):
                    changed += 1
                session.commit()
            except Exception:
                session.rollback()
                logger.exception("could not sync the holiday calendar of project %s", project_id)
    return {"projects": len(project_ids), "changed": changed}
