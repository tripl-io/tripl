"""Combine a flushed alert digest into one outbound call per (destination, message format).

``flush_due_alert_digests`` mints one ``AlertDelivery`` per (rule, scan config)
so templates, Inbox, Retry, and ``_stamp_rule_state`` work identically to the
immediate path. This task shares only the transport call for Slack and email.

Other channels stay on per-delivery dispatch. In a Telegram bundle one rule's rejected
MarkdownV2 would downgrade every rule to plain text, and a partly accepted bundle could
not resume per rule. Jira and Linear create one ticket per delivery, and the create is
not idempotent. A webhook body promises a single ``rule``. PagerDuty events and Teams
cards are built from one delivery. ``demo_sink`` makes no outbound call.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from tripl.alert_templates import render_footer_line
from tripl.jobs.catalog import SEND_ALERT_DIGEST
from tripl.jobs.db import _get_sync_session
from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.alert_rule import AlertRule
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.outbound import channels, smtp
from tripl.services.alerting import owner_notices
from tripl.services.alerting.guards import (
    assert_destination_enabled,
    assert_destination_still_enabled,
    assert_egress_allowed,
    assert_retry_still_wanted,
    assert_rule_active,
    assert_rule_still_active,
)
from tripl.worker.registry import worker_task
from tripl.worker.tasks import alerts, alerts_messages

logger = logging.getLogger(__name__)

# Sections are joined by a blank line. No digest-level envelope is added: every
# default message template already opens with its own "[tripl] N alerts" banner
# (alert_templates.py), and a rule may carry a custom one, so a wrapper would
# either duplicate that or require dropping the operator's template.
_SECTION_SEPARATOR = "\n\n"


def _join_sections(texts: list[str], footer: str) -> str:
    """The sections of one combined digest, with ``footer`` said once, at the end.

    Each section is rendered on its own and so ends with the default
    templates' ``${footer_line}``; three rules on one channel would otherwise
    explain what tripl is three times in one message.
    """
    # Whichever section carries it (a rule with a saved template has none), the
    # footer goes once after the last one.
    if footer and any(text.endswith(footer) for text in texts):
        return _SECTION_SEPARATOR.join(text.removesuffix(footer) for text in texts) + footer
    return _SECTION_SEPARATOR.join(texts)


@worker_task(SEND_ALERT_DIGEST, bind=True)
def send_alert_digest(self: object, delivery_ids: list[str]) -> dict[str, object]:  # noqa: C901, PLR0915
    """Send one message per (destination, message format) for a flushed digest."""
    session = _get_sync_session()
    sent_count = 0
    failed_count = 0
    messages = 0
    # The members this attempt left waiting; one job retry covers them all.
    waiting: list[tuple[int, Exception]] = []
    try:
        deliveries = list(
            session.execute(
                select(AlertDelivery)
                .options(selectinload(AlertDelivery.items))
                .where(AlertDelivery.id.in_([uuid.UUID(value) for value in delivery_ids]))
                .order_by(AlertDelivery.created_at, AlertDelivery.id)
            )
            .scalars()
            .all()
        )
        # Same idempotency as the single-delivery task: a child that dies
        # after a successful send but before its commit loses its lease and the
        # job is re-claimed, and the members that did commit must not be re-sent.
        pending = [
            delivery for delivery in deliveries if delivery.status != AlertDeliveryStatus.sent.value
        ]
        # Collect plain ids before looping: a rollback inside tell_owners expires ORM rows.
        already_sent_ids = [
            delivery.id
            for delivery in deliveries
            if delivery.status == AlertDeliveryStatus.sent.value
        ]
        for sent_id in already_sent_ids:
            owner_notices.tell_owners(session, sent_id)
        if not pending:
            return {"status": "already_sent", "messages": 0, "sent": 0, "failed": 0, "skipped": 0}

        # Single flight, per member: two jobs can carry one member (see
        # ``_claim_delivery``). A member another worker is sending is DROPPED
        # rather than failing the batch, since that worker owns its outcome. So
        # is one already recorded as `failed`, which the claim refuses too.
        now = datetime.now(UTC)
        claimed = [
            delivery for delivery in pending if alerts._claim_delivery(session, delivery, now=now)
        ]
        skipped_count = len(pending) - len(claimed)
        if not claimed:
            return {
                "status": "already_claimed",
                "messages": 0,
                "sent": 0,
                "failed": 0,
                "skipped": skipped_count,
            }
        claimed = [
            delivery for delivery in claimed if not alerts._release_if_held(session, delivery)
        ]
        if not claimed:
            return {
                "status": "held",
                "messages": 0,
                "sent": 0,
                "failed": 0,
                "skipped": skipped_count,
            }

        # (destination_id, message_format) — NOT destination alone. The format
        # comes from the RULE, so two rules on one Slack destination can disagree
        # (`plain` vs `slack_mrkdwn`), and one call carries exactly one format.
        groups: dict[tuple[uuid.UUID, str], list[tuple[AlertDelivery, str]]] = defaultdict(list)
        prepare_failures: list[tuple[AlertDelivery, Exception]] = []

        for delivery in claimed:
            try:
                destination = session.get(AlertDestination, delivery.destination_id)
                rule = session.get(AlertRule, delivery.rule_id)
                scan_config = (
                    session.get(ScanConfig, delivery.scan_config_id)
                    if delivery.scan_config_id is not None
                    else None
                )
                project = session.get(Project, delivery.project_id)
                if (
                    destination is None
                    or rule is None
                    or (delivery.scan_config_id is not None and scan_config is None)
                ):
                    raise ValueError(f"AlertDelivery {delivery.id} is missing related objects")
                assert_egress_allowed(destination, project)
                # Check before rendering to skip AI and sparkline work when a
                # destination or rule was disabled after flush. The group loop
                # re-checks immediately before egress after all renders finish.
                assert_destination_enabled(destination)
                assert_rule_active(rule)

                request = alerts_messages.build_render_request(
                    session,
                    delivery,
                    destination=destination,
                    rule=rule,
                    scan_config=scan_config,
                    project=project,
                )
                ai_explanation: str | None = None
                if rule.ai_explanation_enabled and not (project is not None and project.is_demo):
                    ai_explanation = alerts_messages._build_ai_explanation(request, session=session)
                message_format = request.message_format
                text = alerts_messages._render_delivery_message(
                    request, message_format, ai_explanation=ai_explanation
                )

                snapshot = (
                    dict(delivery.payload_snapshot)
                    if isinstance(delivery.payload_snapshot, dict)
                    else {}
                )
                snapshot["message_format"] = message_format
                snapshot["rendered_message"] = text
                if ai_explanation:
                    snapshot["ai_explanation"] = ai_explanation
                delivery.payload_snapshot = snapshot
                groups[(delivery.destination_id, message_format)].append((delivery, text))
            except Exception as exc:  # recorded per row below
                # NOT finalized here. `_finalize_failed`-style handling starts
                # with a rollback, which would discard the uncommitted snapshot
                # writes of every delivery already prepared in this loop and
                # ship them with an empty body. Collected and drained after the
                # sends instead.
                logger.exception("Failed to prepare digest member %s", delivery.id)
                prepare_failures.append((delivery, exc))

        # Commit rendered snapshots before any outbound send. The send loop
        # rolls back on failure, which would otherwise discard uncommitted
        # snapshots for later groups and leave sent rows without bodies or AI
        # notes in the Inbox.
        session.commit()

        for (destination_id, message_format), members in groups.items():
            destination = session.get(AlertDestination, destination_id)
            if destination is None:  # pragma: no cover - FK guarantees it
                continue
            active_members: list[tuple[AlertDelivery, str]] = []
            inactive: list[AlertDelivery] = []
            for delivery, text in members:
                rule = session.get(AlertRule, delivery.rule_id)
                try:
                    if rule is None:
                        raise ValueError(f"Alert rule {delivery.rule_id} no longer exists")
                    assert_rule_still_active(rule)
                    assert_retry_still_wanted(delivery)
                except ValueError as exc:
                    alerts._finish_failed(delivery, exc)
                    inactive.append(delivery)
                    failed_count += 1
                else:
                    active_members.append((delivery, text))
            session.commit()
            for delivery in inactive:
                alerts._report_finished(session, delivery)
            if not active_members:
                continue
            members = active_members
            body = _join_sections(
                [text for _delivery, text in members],
                render_footer_line(destination.type, message_format),
            )
            try:
                # Re-read the destination toggle from the DB right before egress:
                # worker sessions use ``expire_on_commit=False`` (jobs/db.py), so
                # the cached instance from the prepare loop does not refresh on
                # commit. Inside the try so a disabled destination fails only its
                # own group.
                assert_destination_still_enabled(destination)
                if destination.type == AlertDestinationType.slack:
                    channels.send_slack_message(
                        alerts._resolve_slack_webhook(destination),
                        body,
                        message_format=message_format,
                    )
                elif destination.type == AlertDestinationType.email:
                    email_config, recipients, from_address = alerts._resolve_email_context(
                        session, destination
                    )
                    first_rule = session.get(AlertRule, members[0][0].rule_id)
                    rule_names = {
                        session.get(AlertRule, delivery.rule_id).name  # type: ignore[union-attr]
                        for delivery, _text in members
                    }
                    # Never silently pick one rule's name for a subject that
                    # covers several. One rule uses the single-delivery subject.
                    override = None if len(rule_names) == 1 else f"{len(rule_names)} monitors"
                    smtp.send(
                        relay=email_config,
                        from_address=from_address,
                        recipients=recipients,
                        subject=alerts_messages._build_email_subject(
                            template=destination.email_subject_template,
                            rule=first_rule,  # type: ignore[arg-type]
                            project=session.get(Project, members[0][0].project_id),
                            matched_count=sum(
                                delivery.matched_count for delivery, _text in members
                            ),
                            destination=destination,
                            message_format=message_format,
                            rule_name_override=override,
                        ),
                        body=body,
                    )
                else:  # pragma: no cover - routing keeps other channels out
                    raise ValueError(
                        f"Destination type {destination.type} is not combinable; "
                        "it must be dispatched per delivery"
                    )
            except Exception as exc:  # recorded per row below
                logger.exception(
                    "Failed to send digest to destination %s (%s)", destination_id, message_format
                )
                session.rollback()
                failed: list[AlertDelivery] = []
                for delivery, _text in members:
                    fresh = session.get(AlertDelivery, delivery.id)
                    if fresh is None:
                        continue
                    if alerts._finish_failed(fresh, exc):
                        waiting.append((fresh.dispatch_attempts, exc))
                        continue
                    failed.append(fresh)
                    failed_count += 1
                session.commit()
                for delivery in failed:
                    alerts._report_finished(session, delivery)
                continue

            # One transaction for the whole group. Committing member-by-member
            # would let a crash mid-loop leave the rest `pending` after the
            # message had already gone out — and the next attempt would then
            # send those rules a second time.
            sent_at = datetime.now(UTC)
            for delivery, _text in members:
                alerts._finish_sent(session, delivery, now=sent_at)
                sent_count += 1
            session.commit()
            messages += 1
            sent_member_ids = [delivery.id for delivery, _text in members]
            for delivery, _text in members:
                alerts._report_finished(session, delivery)
            for member_id in sent_member_ids:
                owner_notices.tell_owners(session, member_id)

        # Drained only now, after every successful group has committed, so a
        # rollback here cannot touch a delivery that was actually sent.
        for failed_delivery, failure in prepare_failures:
            session.rollback()
            fresh = session.get(AlertDelivery, failed_delivery.id)
            if fresh is None:
                continue
            retrying = alerts._finish_failed(fresh, failure)
            session.commit()
            if retrying:
                waiting.append((fresh.dispatch_attempts, failure))
                continue
            alerts._report_finished(session, fresh)
            failed_count += 1

        if waiting:
            attempts, error = min(waiting, key=lambda member: member[0])
            raise alerts._retry_later(attempts, error) from error
        return {
            "status": "sent",
            "messages": messages,
            "sent": sent_count,
            "failed": failed_count,
            "skipped": skipped_count,
        }
    finally:
        session.close()
