"""Every Community background task, bound to its function by ``@worker_task``."""

from __future__ import annotations

from tripl.jobs.spec import TaskSpec

SEND_ALERT_DIGEST = TaskSpec("tripl.worker.tasks.alert_digest_send.send_alert_digest")
FLUSH_DUE_ALERT_DIGESTS = TaskSpec("tripl.worker.tasks.alert_flush.flush_due_alert_digests")
NOTIFY_OWNERS = TaskSpec("tripl.worker.tasks.alert_owner_notify.notify_owners")
SEND_ALERT_DELIVERY = TaskSpec("tripl.worker.tasks.alerts.send_alert_delivery")
RESOLVE_PAGERDUTY_INCIDENTS = TaskSpec("tripl.worker.tasks.alerts.resolve_pagerduty_incidents")
SEND_WEEKLY_PLAN_DIGEST = TaskSpec("tripl.worker.tasks.alerts.send_weekly_plan_digest")
CHECK_DEPRECATED_SUNSET_EVENTS = TaskSpec(
    name="tripl.worker.tasks.alerts.check_deprecated_sunset_events",
)
SEED_DEMO_PROJECT = TaskSpec(
    name="tripl.worker.tasks.demo_provision.seed_demo_project",
    lane="warehouse",
)
FILL_DEMO_HISTORY = TaskSpec(
    name="tripl.worker.tasks.demo_provision.fill_demo_history",
    lane="warehouse",
)
PRUNE_DEMO_HISTORY = TaskSpec("tripl.worker.tasks.demo_runtime.prune_demo_history")
WRITE_DEMO_WAREHOUSE = TaskSpec(
    name="tripl.worker.tasks.demo_warehouse.write_demo_warehouse",
    lane="warehouse",
    # A first run backfills the retention window (~28k rows a day, ~850k for the
    # default 30 days); every later run writes five minutes of rows.
    soft_time_limit=15 * 60,
    time_limit=20 * 60,
)
TRANSLATE_DOC = TaskSpec("tripl.worker.tasks.docs_translate.translate_doc")
SNAPSHOT_PROJECT_HEALTH = TaskSpec("tripl.worker.tasks.health.snapshot_project_health")
SYNC_HOLIDAY_CALENDARS = TaskSpec("tripl.worker.tasks.holiday_calendar.sync_holiday_calendars")
CREATE_IMPLEMENTATION_TICKET = TaskSpec(
    name="tripl.worker.tasks.implementation_tickets.create_implementation_ticket",
    max_retries=5,
    retry_backoff=True,
    retry_backoff_max=300,
)
SYNC_IMPLEMENTATION_TICKETS = TaskSpec(
    name="tripl.worker.tasks.implementation_tickets.sync_implementation_tickets",
)
COMMENT_SEEN_IN_DATA = TaskSpec("tripl.worker.tasks.implementation_tickets.comment_seen_in_data")
CHECK_LIFECYCLE_FINDINGS = TaskSpec("tripl.worker.tasks.lifecycle.check_lifecycle_findings")
CLEANUP_SCHEMA_DRIFTS = TaskSpec("tripl.worker.tasks.maintenance.cleanup_schema_drifts")
CLEANUP_SCAN_JOBS = TaskSpec("tripl.worker.tasks.maintenance.cleanup_scan_jobs")
CLEANUP_CHECK_RUNS = TaskSpec("tripl.worker.tasks.maintenance.cleanup_check_runs")
CLEANUP_DISTRIBUTION_DRIFTS = TaskSpec("tripl.worker.tasks.maintenance.cleanup_distribution_drifts")
REQUEUE_STRANDED_ALERT_DELIVERIES = TaskSpec(
    name="tripl.worker.tasks.maintenance.requeue_stranded_alert_deliveries",
)
SWEEP_ORPHAN_PHOTO_BLOBS = TaskSpec("tripl.worker.tasks.maintenance.sweep_orphan_photo_blobs")
RUN_ANOMALY_SETTINGS_DRY_RUN = TaskSpec(
    name="tripl.worker.tasks.metrics.dry_run.run_anomaly_settings_dry_run",
    lane="warehouse",
    max_retries=0,
    # A little above the 15-minute budget, which is checked between scopes: the
    # soft limit only catches a scope that hangs.
    soft_time_limit=17 * 60,
    time_limit=20 * 60,
)
REQUEUE_STRANDED_ANOMALY_DRY_RUNS = TaskSpec(
    name="tripl.worker.tasks.metrics.dry_run.requeue_stranded_anomaly_dry_runs",
)
SWEEP_OVERDUE_SOURCES = TaskSpec("tripl.worker.tasks.metrics.sweep_overdue_sources")
# The two catalog collectors and the scoring they can leave unfinished share
# COLLECT_METRICS' budget shape scaled down: they never run the multi-hour
# event-catalog replay.
COLLECT_METRIC_DEFINITIONS = TaskSpec(
    name="tripl.worker.tasks.metrics.collect_metric_definitions",
    lane="warehouse",
    max_retries=0,
    soft_time_limit=30 * 60,
    time_limit=35 * 60,
)
COLLECT_FACT_METRICS_BATCH = TaskSpec(
    name="tripl.worker.tasks.metrics.collect_fact_metrics_batch",
    lane="warehouse",
    max_retries=0,
    soft_time_limit=30 * 60,
    time_limit=35 * 60,
)
SCORE_PENDING_PROJECT_METRICS = TaskSpec(
    name="tripl.worker.tasks.metrics.score_pending_project_metrics",
    lane="warehouse",
    max_retries=0,
    soft_time_limit=30 * 60,
    time_limit=35 * 60,
)
CHECK_METRICS_DUE = TaskSpec("tripl.worker.tasks.metrics.check_metrics_due")
CHECK_METRIC_DEFINITIONS_DUE = TaskSpec("tripl.worker.tasks.metrics.check_metric_definitions_due")
COLLECT_METRICS = TaskSpec(
    name="tripl.worker.tasks.metrics.collect_metrics",
    lane="warehouse",
    max_retries=0,
    soft_time_limit=24 * 60 * 60,
    time_limit=25 * 60 * 60,
)
SEND_NOTIFICATION_EMAILS = TaskSpec(
    name="tripl.worker.tasks.notification_email.send_notification_emails",
)
SEND_NOTIFICATION_DIGEST = TaskSpec(
    name="tripl.worker.tasks.notification_email.send_notification_digest",
)
PURGE_ORGANIZATION = TaskSpec("tripl.worker.tasks.org_delete.purge_organization")
REQUEUE_STRANDED_ORG_DELETIONS = TaskSpec(
    name="tripl.worker.tasks.org_delete.requeue_stranded_org_deletions",
)
SEND_PLAN_CHANGE_DELIVERY = TaskSpec(
    name="tripl.worker.tasks.plan_change_feed.send_plan_change_delivery",
)
SEND_REVIEW_REMINDERS = TaskSpec("tripl.worker.tasks.review_reminders.send_review_reminders")
RUN_SCAN = TaskSpec(name="tripl.worker.tasks.scan.run_scan", lane="warehouse", max_retries=0)
APPLY_EVENT_GROUPS = TaskSpec(
    name="tripl.worker.tasks.scan.apply_event_groups",
    lane="warehouse",
    max_retries=0,
)
PREVIEW_SCAN_CONFIG_ASYNC = TaskSpec(
    name="tripl.worker.tasks.scan.preview_scan_config_async",
    lane="warehouse",
    max_retries=0,
)
DRY_RUN_SCAN_CONFIG_ASYNC = TaskSpec(
    name="tripl.worker.tasks.scan.dry_run_scan_config_async",
    lane="warehouse",
    max_retries=0,
)
EMBED_SEARCH_DOCUMENTS = TaskSpec(
    name="tripl.worker.tasks.search.embed_search_documents",
    max_retries=2,
)
REINDEX_STALE_SEARCH_DOCUMENTS = TaskSpec(
    name="tripl.worker.tasks.search.reindex_stale_search_documents",
)
REINDEX_ORG_SEARCH_DOCUMENTS = TaskSpec("tripl.worker.tasks.search.reindex_org_search_documents")
REINDEX_SEARCH_BRANCH = TaskSpec("tripl.worker.tasks.search.reindex_search_branch")
REQUEUE_STRANDED_SEARCH_EMBEDDINGS = TaskSpec(
    name="tripl.worker.tasks.search.requeue_stranded_search_embeddings",
)
SEND_TELEMETRY = TaskSpec("tripl.worker.tasks.telemetry.send_telemetry")
