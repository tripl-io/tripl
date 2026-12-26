"""Daily reminders for plan-branch reviews that have waited too long.

Who is due, and the text, live in ``notification_producers`` (source
``"review_reminders"``); this is only the scheduled entry point. The rows go through
the normal notification path, so the bell shows them and the instant sweep or
the daily/weekly digest mails them according to each user's ``email_mode``.
"""

from __future__ import annotations

from datetime import UTC, datetime

from tripl.jobs.catalog import SEND_REVIEW_REMINDERS
from tripl.jobs.db import _get_sync_session
from tripl.worker.registry import worker_task
from tripl.worker.tasks.notification_producers import produce_notifications


@worker_task(SEND_REVIEW_REMINDERS)
def send_review_reminders() -> dict[str, int]:
    """Write a reminder for every review due one; the number written."""
    session = _get_sync_session()
    try:
        return {"reminded": produce_notifications(session, "review_reminders", datetime.now(UTC))}
    finally:
        session.close()
