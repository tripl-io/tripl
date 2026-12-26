"""Background worker application loader and Community schedule table.

Only this module (and tests that inspect
the full registry) imports the task modules; task modules themselves only
import the leaf ``tripl.worker.registry``.
"""

from __future__ import annotations

import importlib
import logging

from tripl import extensions, tenancy
from tripl.crypto import check_cipher
from tripl.jobs.catalog import (
    CHECK_DEPRECATED_SUNSET_EVENTS,
    CHECK_LIFECYCLE_FINDINGS,
    CHECK_METRIC_DEFINITIONS_DUE,
    CHECK_METRICS_DUE,
    CLEANUP_CHECK_RUNS,
    CLEANUP_DISTRIBUTION_DRIFTS,
    CLEANUP_SCAN_JOBS,
    CLEANUP_SCHEMA_DRIFTS,
    FLUSH_DUE_ALERT_DIGESTS,
    PRUNE_DEMO_HISTORY,
    REINDEX_STALE_SEARCH_DOCUMENTS,
    REQUEUE_STRANDED_ALERT_DELIVERIES,
    REQUEUE_STRANDED_ANOMALY_DRY_RUNS,
    REQUEUE_STRANDED_ORG_DELETIONS,
    REQUEUE_STRANDED_SEARCH_EMBEDDINGS,
    SEND_NOTIFICATION_DIGEST,
    SEND_NOTIFICATION_EMAILS,
    SEND_REVIEW_REMINDERS,
    SEND_TELEMETRY,
    SEND_WEEKLY_PLAN_DIGEST,
    SNAPSHOT_PROJECT_HEALTH,
    SWEEP_ORPHAN_PHOTO_BLOBS,
    SWEEP_OVERDUE_SOURCES,
    SYNC_HOLIDAY_CALENDARS,
    SYNC_IMPLEMENTATION_TICKETS,
    WRITE_DEMO_WAREHOUSE,
)
from tripl.jobs.schedules import CronSchedule, ScheduleEntry
from tripl.logging_config import configure_logging
from tripl.observability.tracing import setup_worker_tracing
from tripl.services.settings.app_settings_service import apply_startup_service_overrides
from tripl.worker.registry import TASKS, TaskHandle

logger = logging.getLogger(__name__)

TASK_MODULES: tuple[str, ...] = (
    "tripl.worker.tasks.alert_digest_send",
    "tripl.worker.tasks.alert_flush",
    "tripl.worker.tasks.alert_owner_notify",
    "tripl.worker.tasks.alerts",
    "tripl.worker.tasks.demo_provision",
    "tripl.worker.tasks.demo_runtime",
    "tripl.worker.tasks.demo_warehouse",
    "tripl.worker.tasks.docs_translate",
    "tripl.worker.tasks.health",
    "tripl.worker.tasks.holiday_calendar",
    "tripl.worker.tasks.implementation_tickets",
    "tripl.worker.tasks.lifecycle",
    "tripl.worker.tasks.maintenance",
    "tripl.worker.tasks.metrics",
    "tripl.worker.tasks.metrics.dry_run",
    "tripl.worker.tasks.metrics.freshness_sweep",
    "tripl.worker.tasks.notification_email",
    "tripl.worker.tasks.org_delete",
    "tripl.worker.tasks.plan_change_feed",
    "tripl.worker.tasks.review_reminders",
    "tripl.worker.tasks.scan",
    "tripl.worker.tasks.scan_dry_run",
    "tripl.worker.tasks.search",
    "tripl.worker.tasks.telemetry",
)

COMMUNITY_SCHEDULES: tuple[ScheduleEntry, ...] = (
    ScheduleEntry(
        name="check-metrics-due",
        task=CHECK_METRICS_DUE,
        schedule=CronSchedule(minute="*/5"),
        expires_seconds=5 * 60,
    ),
    ScheduleEntry(
        name="check-metric-definitions-due",
        task=CHECK_METRIC_DEFINITIONS_DUE,
        schedule=CronSchedule(minute="*/5"),
        expires_seconds=5 * 60,
    ),
    ScheduleEntry(
        name="cleanup-schema-drifts",
        task=CLEANUP_SCHEMA_DRIFTS,
        schedule=CronSchedule(hour=3, minute=0),
    ),
    ScheduleEntry(
        name="cleanup-scan-jobs",
        task=CLEANUP_SCAN_JOBS,
        schedule=CronSchedule(hour=4, minute=0),
    ),
    ScheduleEntry(
        name="cleanup-check-runs",
        task=CLEANUP_CHECK_RUNS,
        schedule=CronSchedule(hour=4, minute=30),
    ),
    ScheduleEntry(
        name="cleanup-distribution-drifts",
        task=CLEANUP_DISTRIBUTION_DRIFTS,
        schedule=CronSchedule(hour=5, minute=0),
    ),
    ScheduleEntry(
        name="sweep-orphan-photo-blobs",
        task=SWEEP_ORPHAN_PHOTO_BLOBS,
        schedule=CronSchedule(hour=5, minute=30),
    ),
    ScheduleEntry(
        name="requeue-stranded-alert-deliveries",
        task=REQUEUE_STRANDED_ALERT_DELIVERIES,
        schedule=CronSchedule(minute="*/5"),
        expires_seconds=5 * 60,
    ),
    ScheduleEntry(
        name="requeue-stranded-org-deletions",
        task=REQUEUE_STRANDED_ORG_DELETIONS,
        schedule=CronSchedule(minute=17),
        expires_seconds=60 * 60,
    ),
    ScheduleEntry(
        name="sync-holiday-calendars",
        task=SYNC_HOLIDAY_CALENDARS,
        schedule=CronSchedule(minute=17, hour=2),
    ),
    ScheduleEntry(
        name="send-weekly-plan-digest",
        task=SEND_WEEKLY_PLAN_DIGEST,
        schedule=CronSchedule(day_of_week=1, hour=8, minute=0),
    ),
    ScheduleEntry(
        name="check-deprecated-sunset-events",
        task=CHECK_DEPRECATED_SUNSET_EVENTS,
        schedule=CronSchedule(hour=6, minute=0),
    ),
    ScheduleEntry(
        name="check-lifecycle-findings",
        task=CHECK_LIFECYCLE_FINDINGS,
        schedule=CronSchedule(hour=5, minute=45),
    ),
    ScheduleEntry(
        name="send-telemetry",
        task=SEND_TELEMETRY,
        schedule=CronSchedule(hour=7, minute=13),
    ),
    ScheduleEntry(
        name="snapshot-project-health",
        task=SNAPSHOT_PROJECT_HEALTH,
        schedule=CronSchedule(hour=5, minute=55),
    ),
    ScheduleEntry(
        name="sync-implementation-tickets",
        task=SYNC_IMPLEMENTATION_TICKETS,
        schedule=CronSchedule(minute="*/5"),
        expires_seconds=5 * 60,
    ),
    ScheduleEntry(
        name="reindex-stale-search-documents",
        task=REINDEX_STALE_SEARCH_DOCUMENTS,
        schedule=CronSchedule(minute="*/10"),
        expires_seconds=10 * 60,
    ),
    ScheduleEntry(
        name="requeue-stranded-search-embeddings",
        task=REQUEUE_STRANDED_SEARCH_EMBEDDINGS,
        schedule=CronSchedule(minute="*/15"),
        expires_seconds=15 * 60,
    ),
    ScheduleEntry(
        name="flush-due-alert-digests",
        task=FLUSH_DUE_ALERT_DIGESTS,
        schedule=CronSchedule(minute="*"),
        expires_seconds=60,
    ),
    ScheduleEntry(
        name="sweep-overdue-sources",
        task=SWEEP_OVERDUE_SOURCES,
        schedule=CronSchedule(minute="*/15"),
        expires_seconds=15 * 60,
    ),
    ScheduleEntry(
        name="prune-demo-history",
        task=PRUNE_DEMO_HISTORY,
        schedule=CronSchedule(minute=17, hour=3),
    ),
    ScheduleEntry(
        name="write-demo-warehouse",
        task=WRITE_DEMO_WAREHOUSE,
        schedule=CronSchedule(minute="*/5"),
        expires_seconds=5 * 60,
    ),
    ScheduleEntry(
        name="requeue-stranded-anomaly-dry-runs",
        task=REQUEUE_STRANDED_ANOMALY_DRY_RUNS,
        schedule=CronSchedule(minute="*/5"),
        expires_seconds=5 * 60,
    ),
    ScheduleEntry(
        name="send-instant-notification-emails",
        task=SEND_NOTIFICATION_EMAILS,
        schedule=CronSchedule(minute="*"),
        expires_seconds=60,
    ),
    ScheduleEntry(
        name="send-branch-review-reminders",
        task=SEND_REVIEW_REMINDERS,
        schedule=CronSchedule(hour=6, minute=50),
    ),
    ScheduleEntry(
        name="send-notification-digest-daily",
        task=SEND_NOTIFICATION_DIGEST,
        schedule=CronSchedule(hour=7, minute=0),
        args=("daily",),
    ),
    ScheduleEntry(
        name="send-notification-digest-weekly",
        task=SEND_NOTIFICATION_DIGEST,
        schedule=CronSchedule(day_of_week=1, hour=7, minute=15),
        args=("weekly",),
    ),
)


def configure_worker_runtime() -> None:
    """Apply persisted settings overrides before logging and tracing."""
    apply_startup_service_overrides()
    configure_logging()
    setup_worker_tracing()


def check_secret_cipher() -> None:
    """Refuse to start the worker when an extension's cipher cannot work."""
    try:
        check_cipher()
    except RuntimeError as exc:
        logger.critical("%s", exc)
        raise SystemExit(1) from exc


def load_worker_registry() -> tuple[dict[str, TaskHandle], dict[str, ScheduleEntry]]:
    """Import all Community and Extension task modules and build the schedule map."""
    for module_name in TASK_MODULES:
        importlib.import_module(module_name)

    schedules: dict[str, ScheduleEntry] = {entry.name: entry for entry in COMMUNITY_SCHEDULES}
    for extension in extensions.extensions():
        for module_name in extension.worker_task_modules():
            importlib.import_module(module_name)
        for entry in extension.worker_schedules():
            schedules[entry.name] = entry

    tenancy.check_deployment_mode()
    return dict(TASKS), schedules
