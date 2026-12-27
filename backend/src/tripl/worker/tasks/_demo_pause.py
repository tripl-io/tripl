"""Single idle-pause check shared across demo worker paths.

A demo whose last explicit activity is older than :data:`DEMO_IDLE_PAUSE_MINUTES`
is paused until ``project_service.get_project`` touches
``Project.demo_last_accessed_at``. ``worker.tasks.metrics.schedule.check_metrics_due``
and ``worker.tasks.metrics.freshness_sweep`` must share this rule so paused demos
never raise overdue-scan alerts. Resuming catches up from the shared demo
warehouse, clamped to retention by ``metrics.demo_window``.
"""

from __future__ import annotations

from datetime import datetime, timedelta

# Idle window before a demo pauses (next GET or reset touches
# ``demo_last_accessed_at`` to resume). Must exceed
# ``project_service._DEMO_ACCESS_TOUCH_SECONDS`` (60 s) so active viewing
# never lapses between timestamp writes.
DEMO_IDLE_PAUSE_MINUTES = 6 * 60


def is_demo_paused(
    seeded_at: datetime | None,
    last_accessed: datetime | None,
    now: datetime,
) -> bool:
    """Return whether the demo's latest activity is older than the idle window.

    Uses ``last_accessed`` or falls back to ``seeded_at`` so a fresh demo stays
    active for one window. Returns ``True`` when both timestamps are missing so
    half-seeded demos are never collected concurrently with seeding.
    """
    activity = last_accessed or seeded_at
    if activity is None:
        return True
    return activity < now - timedelta(minutes=DEMO_IDLE_PAUSE_MINUTES)
