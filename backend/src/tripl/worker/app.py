"""Background worker application loader and Community schedule table.

Replaces ``tripl.worker.celery_app``. Only this module (and tests that inspect
the full registry) imports the 24 task modules; task modules themselves only
import the leaf ``tripl.worker.registry``.
"""

from __future__ import annotations

import importlib
import logging

from tripl import extensions, tenancy
from tripl.crypto import check_cipher
from tripl.logging_config import configure_logging
from tripl.observability.tracing import setup_worker_tracing
from tripl.services.app_settings_service import apply_startup_service_overrides
from tripl.worker.registry import TASKS, TaskHandle
from tripl.worker.schedules import CronSchedule, ScheduleEntry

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
        task="tripl.worker.tasks.metrics.check_metrics_due",
        schedule=CronSchedule(minute="*/5"),
        expires_seconds=5 * 60,
        catchup="skip",
    ),
    ScheduleEntry(
        name="check-metric-definitions-due",
        task="tripl.worker.tasks.metrics.check_metric_definitions_due",
        schedule=CronSchedule(minute="*/5"),
        expires_seconds=5 * 60,
        catchup="skip",
    ),
    ScheduleEntry(
        name="cleanup-schema-drifts",
        task="tripl.worker.tasks.maintenance.cleanup_schema_drifts",
        schedule=CronSchedule(hour=3, minute=0),
        catchup="coalesce_one",
    ),
    ScheduleEntry(
        name="cleanup-scan-jobs",
        task="tripl.worker.tasks.maintenance.cleanup_scan_jobs",
        schedule=CronSchedule(hour=4, minute=0),
        catchup="coalesce_one",
    ),
    ScheduleEntry(
        name="cleanup-check-runs",
        task="tripl.worker.tasks.maintenance.cleanup_check_runs",
        schedule=CronSchedule(hour=4, minute=30),
        catchup="coalesce_one",
    ),
    ScheduleEntry(
        name="cleanup-distribution-drifts",
        task="tripl.worker.tasks.maintenance.cleanup_distribution_drifts",
        schedule=CronSchedule(hour=5, minute=0),
        catchup="coalesce_one",
    ),
    ScheduleEntry(
        name="sweep-orphan-photo-blobs",
        task="tripl.worker.tasks.maintenance.sweep_orphan_photo_blobs",
        schedule=CronSchedule(hour=5, minute=30),
        catchup="coalesce_one",
    ),
    ScheduleEntry(
        name="requeue-stranded-alert-deliveries",
        task="tripl.worker.tasks.maintenance.requeue_stranded_alert_deliveries",
        schedule=CronSchedule(minute="*/5"),
        expires_seconds=5 * 60,
        catchup="skip",
    ),
    ScheduleEntry(
        name="requeue-stranded-org-deletions",
        task="tripl.worker.tasks.org_delete.requeue_stranded_org_deletions",
        schedule=CronSchedule(minute=17),
        expires_seconds=60 * 60,
        catchup="skip",
    ),
    ScheduleEntry(
        name="sync-holiday-calendars",
        task="tripl.worker.tasks.holiday_calendar.sync_holiday_calendars",
        schedule=CronSchedule(minute=17, hour=2),
        catchup="coalesce_one",
    ),
    ScheduleEntry(
        name="send-weekly-plan-digest",
        task="tripl.worker.tasks.alerts.send_weekly_plan_digest",
        schedule=CronSchedule(day_of_week=1, hour=8, minute=0),
        catchup="coalesce_one",
    ),
    ScheduleEntry(
        name="check-deprecated-sunset-events",
        task="tripl.worker.tasks.alerts.check_deprecated_sunset_events",
        schedule=CronSchedule(hour=6, minute=0),
        catchup="coalesce_one",
    ),
    ScheduleEntry(
        name="check-lifecycle-findings",
        task="tripl.worker.tasks.lifecycle.check_lifecycle_findings",
        schedule=CronSchedule(hour=5, minute=45),
        catchup="coalesce_one",
    ),
    ScheduleEntry(
        name="send-telemetry",
        task="tripl.worker.tasks.telemetry.send_telemetry",
        schedule=CronSchedule(hour=7, minute=13),
        catchup="coalesce_one",
    ),
    ScheduleEntry(
        name="snapshot-project-health",
        task="tripl.worker.tasks.health.snapshot_project_health",
        schedule=CronSchedule(hour=5, minute=55),
        catchup="coalesce_one",
    ),
    ScheduleEntry(
        name="sync-implementation-tickets",
        task="tripl.worker.tasks.implementation_tickets.sync_implementation_tickets",
        schedule=CronSchedule(minute="*/5"),
        expires_seconds=5 * 60,
        catchup="skip",
    ),
    ScheduleEntry(
        name="reindex-stale-search-documents",
        task="tripl.worker.tasks.search.reindex_stale_search_documents",
        schedule=CronSchedule(minute="*/10"),
        expires_seconds=10 * 60,
        catchup="skip",
    ),
    ScheduleEntry(
        name="requeue-stranded-search-embeddings",
        task="tripl.worker.tasks.search.requeue_stranded_search_embeddings",
        schedule=CronSchedule(minute="*/15"),
        expires_seconds=15 * 60,
        catchup="skip",
    ),
    ScheduleEntry(
        name="flush-due-alert-digests",
        task="tripl.worker.tasks.alert_flush.flush_due_alert_digests",
        schedule=CronSchedule(minute="*"),
        expires_seconds=60,
        catchup="skip",
    ),
    ScheduleEntry(
        name="sweep-overdue-sources",
        task="tripl.worker.tasks.metrics.sweep_overdue_sources",
        schedule=CronSchedule(minute="*/15"),
        expires_seconds=15 * 60,
        catchup="skip",
    ),
    ScheduleEntry(
        name="prune-demo-history",
        task="tripl.worker.tasks.demo_runtime.prune_demo_history",
        schedule=CronSchedule(minute=17, hour=3),
        catchup="coalesce_one",
    ),
    ScheduleEntry(
        name="write-demo-warehouse",
        task="tripl.worker.tasks.demo_warehouse.write_demo_warehouse",
        schedule=CronSchedule(minute="*/5"),
        expires_seconds=5 * 60,
        catchup="skip",
    ),
    ScheduleEntry(
        name="requeue-stranded-anomaly-dry-runs",
        task="tripl.worker.tasks.metrics.dry_run.requeue_stranded_anomaly_dry_runs",
        schedule=CronSchedule(minute="*/5"),
        expires_seconds=5 * 60,
        catchup="skip",
    ),
    ScheduleEntry(
        name="send-instant-notification-emails",
        task="tripl.worker.tasks.notification_email.send_notification_emails",
        schedule=CronSchedule(minute="*"),
        expires_seconds=60,
        catchup="skip",
    ),
    ScheduleEntry(
        name="send-branch-review-reminders",
        task="tripl.worker.tasks.review_reminders.send_review_reminders",
        schedule=CronSchedule(hour=6, minute=50),
        catchup="coalesce_one",
    ),
    ScheduleEntry(
        name="send-notification-digest-daily",
        task="tripl.worker.tasks.notification_email.send_notification_digest",
        schedule=CronSchedule(hour=7, minute=0),
        args=("daily",),
        catchup="coalesce_one",
    ),
    ScheduleEntry(
        name="send-notification-digest-weekly",
        task="tripl.worker.tasks.notification_email.send_notification_digest",
        schedule=CronSchedule(day_of_week=1, hour=7, minute=15),
        args=("weekly",),
        catchup="coalesce_one",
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
