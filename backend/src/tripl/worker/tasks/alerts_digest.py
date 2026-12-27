from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.jobs.catalog import CHECK_DEPRECATED_SUNSET_EVENTS, SEND_WEEKLY_PLAN_DIGEST
from tripl.jobs.db import _get_sync_session
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.project import Project
from tripl.outbound import http
from tripl.outbound.plain import ChannelTarget, PlainMessage, send_plain_message
from tripl.outbound.smtp import EmailConfig
from tripl.services.alerting.guards import (
    assert_destination_still_enabled,
    assert_egress_allowed,
)
from tripl.services.orgs.active_org_scope import project_in_active_org
from tripl.services.settings import app_settings_service
from tripl.worker.registry import worker_task
from tripl.worker.tasks.alerts_messages import (
    _build_plan_digest_message,
    _build_sunset_alert_message,
)

logger = logging.getLogger(__name__)

# The email subject titles of the two messages; the send pairs each with the
# ``[project]`` prefix.
DIGEST_SUBJECT_TITLE = "Weekly tripl digest"
# Worded as the weekly digest's own counter line ("- Deprecated events still
# receiving data: N"): this daily message is that line expanded.
SUNSET_SUBJECT_TITLE = "Deprecated events still receiving data"


def _send_digest_to_destination(
    *,
    destination: AlertDestination,
    message: str,
    project: Project,
    email_config: EmailConfig,
    subject_title: str,
) -> None:
    """Send one digest message after checking demo egress and destination state.

    The egress check covers a caller that misses the demo filter in SQL. Run the
    enabled check after the message is built: a destination can be switched off
    meanwhile, and ``expire_on_commit=False`` leaves the loaded row stale.
    """
    assert_egress_allowed(destination, project)
    assert_destination_still_enabled(destination)
    target = ChannelTarget.from_destination(destination)
    if destination.type == AlertDestinationType.slack and target.webhook_url:
        http.reject_private_target(target.webhook_url, field="Slack webhook URL")
    send_plain_message(
        target,
        PlainMessage(
            subject=f"[{project.name}] {subject_title}",
            text=message,
            # Both tasks select Slack and email destinations only.
            webhook_payload={},
            teams_message={},
            pagerduty_events=(),
        ),
        relay=email_config,
    )


class _OrgEmailConfigs:
    """Cache each project's organization SMTP relay for one task run."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._by_org: dict[uuid.UUID, EmailConfig] = {}

    def for_project(self, project: Project) -> EmailConfig:
        org_id = project.organization_id
        if org_id not in self._by_org:
            self._by_org[org_id] = app_settings_service.get_email_config_sync(
                self._session, org_id=org_id
            )
        return self._by_org[org_id]


def _send_per_project(
    session: Session,
    rows: list[tuple[Project, AlertDestination]],
    build: Callable[..., str | None],
    *,
    now: datetime,
    label: str,
    subject_title: str,
) -> tuple[int, int]:
    """Build one message per project and send it to its destinations.

    One project's failure is counted and rolled back, so the projects after it
    still get theirs. Returns ``(sent, failed)`` counted in destinations.
    """
    by_project: dict[uuid.UUID, tuple[Project, list[tuple[uuid.UUID, AlertDestination]]]] = {}
    for project, destination in rows:
        entry = by_project.setdefault(project.id, (project, []))
        entry[1].append((destination.id, destination))
    email_configs = _OrgEmailConfigs(session)
    sent = 0
    failed = 0
    for project_id, (project, destinations) in by_project.items():
        try:
            message = build(session, project=project, now=now)
        except Exception:
            session.rollback()
            failed += len(destinations)
            logger.warning("Failed to build %s for project %s", label, project_id, exc_info=True)
            continue
        if message is None:
            continue
        for destination_id, destination in destinations:
            try:
                _send_digest_to_destination(
                    destination=destination,
                    message=message,
                    project=project,
                    email_config=email_configs.for_project(project),
                    subject_title=subject_title,
                )
                sent += 1
            except Exception:
                session.rollback()
                failed += 1
                logger.warning(
                    "Failed to send %s to destination %s", label, destination_id, exc_info=True
                )
    return sent, failed


@worker_task(SEND_WEEKLY_PLAN_DIGEST)
def send_weekly_plan_digest() -> dict[str, int]:
    """Send the weekly plan summary to enabled Slack and email destinations."""
    session = _get_sync_session()
    try:
        rows = session.execute(
            select(Project, AlertDestination)
            .join(AlertDestination, AlertDestination.project_id == Project.id)
            .where(
                # Demo projects are zero-egress (website/docs/use/demo-workspace.md).
                # Exclude them in SQL so stray DB rows are never sent and never
                # inflate ``destinations_checked`` or ``failed``.
                Project.is_demo.is_(False),
                project_in_active_org(),
                AlertDestination.enabled.is_(True),
                # The destination's own switch: its alerts keep going out, only
                # the weekly digest stops.
                AlertDestination.weekly_digest_enabled.is_(True),
                AlertDestination.type.in_(
                    [AlertDestinationType.slack.value, AlertDestinationType.email.value]
                ),
            )
            .order_by(Project.name, AlertDestination.name)
        ).all()
        sent, failed = _send_per_project(
            session,
            [(project, destination) for project, destination in rows],
            _build_plan_digest_message,
            now=datetime.now(UTC),
            label="weekly digest",
            subject_title=DIGEST_SUBJECT_TITLE,
        )
        return {"destinations_checked": len(rows), "sent": sent, "failed": failed}
    finally:
        session.close()


@worker_task(CHECK_DEPRECATED_SUNSET_EVENTS)
def check_deprecated_sunset_events() -> dict[str, int]:
    """Alert daily on deprecated events still receiving data past ``sunset_at``.

    Schedule it after ``check_lifecycle_findings``, or it reports the previous day's
    findings. An unchanged list is sent again every day on purpose. The count matches
    the weekly digest, but at most ``_SUNSET_ALERT_MAX_EVENTS`` events are named.
    """
    session = _get_sync_session()
    try:
        rows = session.execute(
            select(Project, AlertDestination)
            .join(AlertDestination, AlertDestination.project_id == Project.id)
            .where(
                # Same reasoning as the weekly digest above: this task resolves
                # its destinations the same way and is equally outside the API's
                # demo guard.
                Project.is_demo.is_(False),
                project_in_active_org(),
                AlertDestination.enabled.is_(True),
                AlertDestination.type.in_(
                    [AlertDestinationType.slack.value, AlertDestinationType.email.value]
                ),
            )
            .order_by(Project.name, AlertDestination.name)
        ).all()
        sent, failed = _send_per_project(
            session,
            [(project, destination) for project, destination in rows],
            _build_sunset_alert_message,
            now=datetime.now(UTC),
            label="sunset alert",
            subject_title=SUNSET_SUBJECT_TITLE,
        )
        return {"destinations_checked": len(rows), "sent": sent, "failed": failed}
    finally:
        session.close()
