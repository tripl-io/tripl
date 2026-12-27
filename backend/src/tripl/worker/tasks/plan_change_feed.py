"""Send one plan change feed message (a merged branch's changelog).

Messages go out through ``tripl.outbound.channels``, which neither validates the
configured URL nor refuses demo projects. This module must validate the URL, call
``http.reject_private_target`` before each send and call ``assert_egress_allowed``.

The unit of work is a ``plan_change_deliveries`` row, one per (merge revision,
destination). A row already ``sent`` is a no-op, and a committed lease keeps two running
jobs off one row. A worker that dies after the send but before the commit leaves the row
``pending``, so it is sent again once the lease expires. Webhook receivers need
``idempotency_key`` to drop that repeat.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from tripl.alert_templates import (
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
    format_alert_link,
)
from tripl.alerting_validation import validate_webhook_target_url
from tripl.jobs.catalog import SEND_PLAN_CHANGE_DELIVERY
from tripl.jobs.db import _get_sync_session
from tripl.models.alert_delivery import AlertDeliveryStatus
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.organization import Organization
from tripl.models.plan_change_delivery import CLAIM_LEASE_MINUTES, PlanChangeDelivery
from tripl.models.project import Project
from tripl.outbound import channels, http
from tripl.schemas.plan_revision import PlanChangelogItem
from tripl.services.alerting.guards import SendRefusedError, assert_egress_allowed
from tripl.services.plan.plan_changelog import render_markdown, render_slack
from tripl.services.projects.project_links import project_url
from tripl.services.settings import app_settings_service
from tripl.worker.exceptions import DeferTask, RetryTask
from tripl.worker.registry import worker_task
from tripl.worker.tasks._errors import is_transient_send_error
from tripl.worker.tasks.alerts import _resolve_slack_webhook

logger = logging.getLogger(__name__)

#: Sends tried before a transient error is given up on.
MAX_ATTEMPTS = 3
#: Most Markdown characters a webhook body carries.
WEBHOOK_MARKDOWN_MAX_CHARS = 100_000


def _claim(session: Session, delivery_id: uuid.UUID, *, now: datetime) -> bool:
    """Take the single-flight lease on a pending row; False means someone else has it."""
    claimed = session.execute(
        update(PlanChangeDelivery)
        .where(
            PlanChangeDelivery.id == delivery_id,
            PlanChangeDelivery.status == AlertDeliveryStatus.pending.value,
            or_(
                PlanChangeDelivery.claimed_at.is_(None),
                PlanChangeDelivery.claimed_at < now - timedelta(minutes=CLAIM_LEASE_MINUTES),
            ),
        )
        .values(claimed_at=now, attempts=PlanChangeDelivery.attempts + 1)
        .execution_options(synchronize_session=False)
    )
    session.commit()
    return bool(getattr(claimed, "rowcount", 0) == 1)


def _project_link(session: Session, project: Project, branch_id: str | None) -> str:
    base_url = app_settings_service.get_runtime_config_sync(session).app_base_url
    org_slug = session.scalar(
        select(Organization.slug).where(Organization.id == project.organization_id)
    )
    if not base_url or not org_slug:
        return ""
    path = f"/branches/{branch_id}" if branch_id else ""
    return project_url(org_slug, project.slug, path, base_url=base_url)


def _heading(changelog: dict[str, Any]) -> str:
    branch = changelog.get("branch_name") or "a branch"
    who = changelog.get("merged_by") or changelog.get("author")
    return f"Plan changes: {branch} merged" + (f" by {who}" if who else "")


#: ``outbound.http`` words an HTTP failure as "HTTP 503 from <url>".
_RETRYABLE_HTTP_RE = re.compile(r"\bHTTP (429|5\d\d) from\b")
#: A webhook body carries at most this many ``items``; the rest are counted.
WEBHOOK_MAX_ITEMS = 1000


def _is_retryable(error: Exception) -> bool:
    """A network blip, a rate limit (429) or a server error (5xx)."""
    if isinstance(error, SendRefusedError):
        return False
    text = str(error)
    return is_transient_send_error(text) or bool(_RETRYABLE_HTTP_RE.search(text))


def _truncate_markdown(markdown: str) -> str:
    if len(markdown) <= WEBHOOK_MARKDOWN_MAX_CHARS:
        return markdown
    cut = markdown[:WEBHOOK_MARKDOWN_MAX_CHARS]
    return cut[: cut.rfind("\n") + 1 or WEBHOOK_MARKDOWN_MAX_CHARS] + "…\n"


def _send(
    session: Session,
    delivery: PlanChangeDelivery,
    destination: AlertDestination,
    project: Project,
) -> None:
    changelog = delivery.changelog or {}
    items = [PlanChangelogItem.model_validate(item) for item in changelog.get("items", [])]
    summary = {str(k): int(v) for k, v in (changelog.get("summary") or {}).items()}
    housekeeping_count = int(changelog.get("housekeeping_count") or 0)
    url = _project_link(session, project, changelog.get("branch_id"))

    if destination.type == AlertDestinationType.slack:
        webhook_url = _resolve_slack_webhook(destination)
        http.reject_private_target(webhook_url, field="Slack webhook URL")
        text = render_slack(
            items,
            summary,
            heading=_heading(changelog),
            link=format_alert_link(
                f"Open the branch in {project.name}", url, ALERT_MESSAGE_FORMAT_SLACK_MRKDWN
            )
            if url
            else "",
        )
        channels.send_slack_message(
            webhook_url, text, message_format=ALERT_MESSAGE_FORMAT_SLACK_MRKDWN
        )
        return

    if destination.type == AlertDestinationType.webhook:
        try:
            target_url = validate_webhook_target_url(
                channels.decrypt_secret(destination.target_url_encrypted)
            )
        except ValueError as exc:
            raise ValueError(
                "Webhook destination configuration is invalid. Update the target URL."
            ) from exc
        header_value = (
            channels.decrypt_secret(destination.webhook_header_value_encrypted)
            if destination.webhook_header_value_encrypted
            else None
        )
        # SSRF re-check at send time (DNS-rebinding defense).
        http.reject_private_target(target_url, field="Webhook target_url")
        markdown = render_markdown(
            items, summary, housekeeping_count=housekeeping_count, title=_heading(changelog)
        )
        payload: dict[str, object] = {
            "event": "plan_changes",
            "idempotency_key": f"{delivery.revision_id}:{delivery.destination_id}",
            "project": {"id": str(project.id), "slug": project.slug, "name": project.name},
            "revision_id": str(delivery.revision_id),
            "branch": {"id": changelog.get("branch_id"), "name": changelog.get("branch_name")},
            "author": changelog.get("author"),
            "merged_by": changelog.get("merged_by"),
            "url": url or None,
            "summary": summary,
            "housekeeping_count": housekeeping_count,
            "items": [item.model_dump(mode="json") for item in items[:WEBHOOK_MAX_ITEMS]],
            "items_total": len(items),
            "items_truncated": len(items) > WEBHOOK_MAX_ITEMS,
            "markdown": _truncate_markdown(markdown),
        }
        channels.send_webhook_message(
            target_url,
            payload,
            header_name=destination.webhook_header_name,
            header_value=header_value,
        )
        return

    raise ValueError(f"Plan changes cannot be sent to a {destination.type} destination")


def _check_still_allowed(destination: AlertDestination, project: Project) -> None:
    """Re-read at send time: the destination may have been turned off since the merge."""
    if not destination.enabled:
        raise ValueError("The destination is disabled. Nothing was sent.")
    if not destination.plan_changes_enabled:
        raise ValueError("The destination no longer receives plan changes. Nothing was sent.")
    if destination.type not in (AlertDestinationType.slack, AlertDestinationType.webhook):
        raise ValueError("Plan changes can only be sent to Slack or webhook destinations.")
    assert_egress_allowed(destination, project)


@worker_task(SEND_PLAN_CHANGE_DELIVERY, bind=True)
def send_plan_change_delivery(self: object, delivery_id: str) -> dict[str, object]:
    """Deliver one merged-branch plan changelog to Slack or a webhook."""
    session = _get_sync_session()
    try:
        row_id = uuid.UUID(delivery_id)
        delivery = session.get(PlanChangeDelivery, row_id)
        if delivery is None:
            return {"status": "missing", "delivery_id": delivery_id}
        # At-least-once delivery: a row already sent is a no-op.
        if delivery.status == AlertDeliveryStatus.sent.value:
            return {"status": "sent", "delivery_id": delivery_id}
        now = datetime.now(UTC)
        if not _claim(session, row_id, now=now):
            # Another worker may hold the 15-minute domain lease; defer until
            # that lease lapses rather than reporting success and stranding the row.
            session.refresh(delivery)
            if delivery.status == AlertDeliveryStatus.sent.value:
                return {"status": "sent", "delivery_id": delivery_id}
            if delivery.status == AlertDeliveryStatus.pending.value and delivery.claimed_at:
                wake_at = delivery.claimed_at + timedelta(minutes=CLAIM_LEASE_MINUTES, seconds=2)
                if (
                    wake_at > now
                    and getattr(getattr(self, "request", None), "id", "inline") != "inline"
                ):
                    raise DeferTask(wake_at, reason="domain lease held by another worker")
            return {"status": "skipped", "delivery_id": delivery_id}
        session.refresh(delivery)
        try:
            # ``supervisor.reconcile_plan_change_deliveries`` re-queues a row whose
            # job died mid-send; without a bound it would do so forever.
            if delivery.attempts > MAX_ATTEMPTS:
                raise ValueError(f"Gave up after {MAX_ATTEMPTS} attempts without an outcome.")
            destination = session.get(AlertDestination, delivery.destination_id)
            project = session.get(Project, delivery.project_id)
            if destination is None or project is None:
                raise ValueError("The destination or project no longer exists. Nothing was sent.")
            _check_still_allowed(destination, project)
            _send(session, delivery, destination, project)
        except Exception as exc:  # every failure ends in a recorded status
            session.rollback()
            failed_row = session.get(PlanChangeDelivery, row_id)
            if failed_row is None:
                return {"status": "missing", "delivery_id": delivery_id}
            delivery = failed_row
            delivery.claimed_at = None
            if _is_retryable(exc) and delivery.attempts < MAX_ATTEMPTS:
                session.commit()
                countdown = 30 * 2 ** (delivery.attempts - 1)
                raise RetryTask(exc, countdown=countdown, max_retries=MAX_ATTEMPTS) from exc
            logger.exception("Failed to send plan change delivery %s", delivery_id)
            delivery.status = AlertDeliveryStatus.failed.value
            delivery.error_message = str(exc)[:2000]
            session.commit()
            return {"status": "failed", "delivery_id": delivery_id, "error": str(exc)}
        delivery.status = AlertDeliveryStatus.sent.value
        delivery.sent_at = datetime.now(UTC)
        delivery.error_message = None
        delivery.claimed_at = None
        session.commit()
        return {"status": "sent", "delivery_id": delivery_id}
    finally:
        session.close()
