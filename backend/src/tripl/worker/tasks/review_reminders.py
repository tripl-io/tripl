"""Daily reminders for plan-branch reviews that have waited too long.

Who is due, and the text, live in ``notification_producers`` (source
``"review_reminders"``); this is only the beat entry point. The rows go through
the normal notification path, so the bell shows them and the instant sweep or
the daily/weekly digest mails them according to each user's ``email_mode``.
"""

from __future__ import annotations

from datetime import UTC, datetime

from tripl.worker.celery_app import celery_app
from tripl.worker.db import _get_sync_session
from tripl.worker.tasks.notification_producers import produce_notifications


@celery_app.task(name="tripl.worker.tasks.review_reminders.send_review_reminders")  # type: ignore[untyped-decorator]
def send_review_reminders() -> dict[str, int]:
    """Write a reminder for every review due one; the number written."""
    session = _get_sync_session()
    try:
        return {"reminded": produce_notifications(session, "review_reminders", datetime.now(UTC))}
    finally:
        session.close()
