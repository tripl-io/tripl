"""One outbound message per destination, for a scheduled digest.

``flush_due_alert_digests`` mints one ``AlertDelivery`` per (rule, scan config)
— that is what keeps per-rule templates, the Inbox, delivery history, Retry and
``_stamp_rule_state`` working exactly as they do on the immediate path. But
dispatching them one by one means a destination with N rules gets N separate
messages at 09:00, which is the burst the digest exists to remove.

So the combining happens at the TRANSPORT layer and nowhere else: every
delivery is still prepared individually, through the same guards and the same
renderer ``send_alert_delivery`` uses, and only the outbound call is shared.
Nothing about the row model, the templates or the schema changes.

**Only Slack and email combine.** Each of them is exactly one outbound call per
delivery today, so bundling is a straight concatenation with no new failure
mode. Deliberately excluded:

* **Telegram** — it already splits ONE delivery across several messages against
  a 4096-character ceiling and carries a per-delivery resume set plus a
  MarkdownV2→plain fallback. Bundling would make one rule's bad template
  silently downgrade every other rule in the digest, and a partially-accepted
  group has no per-rule resume story. It keeps today's path.
* **Jira / Linear** — one ticket per delivery is the documented contract, the
  create is not idempotent, and its dedup guard is a per-delivery external id.
* **Webhook** — the body is a documented singular-``rule`` consumer contract.
* **demo_sink** — local, non-sendable; there is no call to share.

Anything not combined is simply dispatched the way it always was, so this task
is never the only path to a channel.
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
from tripl.services.alerting.guards import (
    assert_destination_enabled,
    assert_destination_still_enabled,
    assert_egress_allowed,
    assert_retry_still_wanted,
    assert_rule_active,
    assert_rule_still_active,
)
from tripl.worker.registry import worker_task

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
    from tripl.worker.tasks.alerts import (
        _claim_delivery,
        _enqueue_owner_followup,
        _finish_failed,
        _finish_sent,
        _release_if_held,
        _report_finished,
        _resolve_email_context,
        _resolve_slack_webhook,
        _retry_later,
    )
    from tripl.worker.tasks.alerts_messages import (
        _build_ai_explanation,
        _build_email_subject,
        _render_delivery_message,
        build_render_request,
    )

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
        # What a re-run still owes the members that DID commit as sent: their
        # owner follow-up (F07, #260), in case the run that sent them died
        # before queueing it. Idempotent — the follow-up claims per owner.
        for delivery in deliveries:
            if delivery.status == AlertDeliveryStatus.sent.value:
                _enqueue_owner_followup(session, delivery)
        if not pending:
            return {"status": "already_sent", "messages": 0, "sent": 0, "failed": 0, "skipped": 0}

        # Single flight, per member: two jobs can carry one member (see
        # ``_claim_delivery``). A member another worker is sending is DROPPED
        # rather than failing the batch, since that worker owns its outcome. So
        # is one already recorded as `failed`, which the claim refuses too.
        now = datetime.now(UTC)
        claimed = [delivery for delivery in pending if _claim_delivery(session, delivery, now=now)]
        skipped_count = len(pending) - len(claimed)
        if not claimed:
            return {
                "status": "already_claimed",
                "messages": 0,
                "sent": 0,
                "failed": 0,
                "skipped": skipped_count,
            }
        claimed = [delivery for delivery in claimed if not _release_if_held(session, delivery)]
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
                scan_config = session.get(ScanConfig, delivery.scan_config_id)
                project = session.get(Project, delivery.project_id)
                if destination is None or rule is None or scan_config is None:
                    raise ValueError(f"AlertDelivery {delivery.id} is missing related objects")
                assert_egress_allowed(destination, project)
                # The same hole as the per-delivery task's, and a wider window
                # than it looks: the flush selects only enabled
                # destinations, but its members are ordinary `pending` rows that
                # this task picks up afterwards — a queue hop later, or fifteen
                # minutes later through the reaper — and the toggle moves in
                # between. Inside the per-member try, so a destination switched
                # off between the flush and pickup fails its own members with a
                # truthful reason while the rest of the batch still ships.
                #
                # And, like the per-delivery task's, this one is the CHEAP
                # half: what it saves is the AI round-trip and the sparkline
                # queries below, not the message. The send is further from its
                # check here than anywhere else in the pipeline — EVERY member
                # of the batch is rendered and committed before the first
                # outbound call, so a destination with four rules waits out
                # four renders — which is why the group loop re-reads the
                # toggle immediately before egress.
                assert_destination_enabled(destination)
                assert_rule_active(rule)

                request = build_render_request(
                    session,
                    delivery,
                    destination=destination,
                    rule=rule,
                    scan_config=scan_config,
                    project=project,
                )
                ai_explanation: str | None = None
                if rule.ai_explanation_enabled and not (project is not None and project.is_demo):
                    ai_explanation = _build_ai_explanation(request, session=session)
                message_format = request.message_format
                text = _render_delivery_message(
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

        # Every prepared body is made durable BEFORE the first outbound call.
        # Nothing above this line is committed, and the send
        # loop's failure arm below opens with ``session.rollback()`` — which is
        # not scoped to the group that failed. It threw away the rendered
        # snapshot of every OTHER group still waiting its turn and expired those
        # instances, so the next group, whose message went out fine, re-read the
        # pre-render snapshot from the database and committed `sent` over it:
        # the Inbox showed no body for a message the reader had received, and
        # ``_recent_alert_history`` told the model no AI note accompanied a note
        # it had in fact written.
        #
        # A rendered snapshot on a still-`pending` row is the established state
        # in this codebase rather than a new one — the Telegram path commits one
        # mid-send after each part it lands, and ``send_alert_delivery`` stamps
        # one onto a row it is about to mark `failed`. The failure arm's own
        # members get the same protection for free: a rollback can now only undo
        # back to here, so they keep the body the Inbox and Retry need.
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
                    _finish_failed(delivery, exc)
                    inactive.append(delivery)
                    failed_count += 1
                else:
                    active_members.append((delivery, text))
            session.commit()
            for delivery in inactive:
                _report_finished(session, delivery)
            if not active_members:
                continue
            members = active_members
            body = _join_sections(
                [text for _delivery, text in members],
                render_footer_line(destination.type, message_format),
            )
            try:
                # The toggle as of NOW, not as of the prepare loop that cleared
                # this member. Everything between the two is
                # work: every member of the batch rendered, its AI note built,
                # and the whole lot committed at the line above. A re-READ,
                # because ``session.get`` hands back the very instance the
                # prepare loop already checked — worker sessions are
                # ``expire_on_commit=False`` (jobs/db.py), so not even that
                # commit expires it.
                #
                # Inside the try, so a destination switched off mid-flush fails
                # its own group exactly the way a refused POST would: each of
                # its members `failed` with the toggle named in the row the
                # Inbox shows, every other group in the batch untouched.
                assert_destination_still_enabled(destination)
                if destination.type == AlertDestinationType.slack:
                    channels.send_slack_message(
                        _resolve_slack_webhook(destination),
                        body,
                        message_format=message_format,
                    )
                elif destination.type == AlertDestinationType.email:
                    email_config, recipients, from_address = _resolve_email_context(
                        session, destination
                    )
                    first_rule = session.get(AlertRule, members[0][0].rule_id)
                    rule_names = {
                        session.get(AlertRule, delivery.rule_id).name  # type: ignore[union-attr]
                        for delivery, _text in members
                    }
                    # Never silently pick one rule's name for a subject that
                    # covers several. One rule keeps today's exact subject.
                    override = None if len(rule_names) == 1 else f"{len(rule_names)} monitors"
                    smtp.send(
                        relay=email_config,
                        from_address=from_address,
                        recipients=recipients,
                        subject=_build_email_subject(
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
                    if _finish_failed(fresh, exc):
                        waiting.append((fresh.dispatch_attempts, exc))
                        continue
                    failed.append(fresh)
                    failed_count += 1
                session.commit()
                for delivery in failed:
                    _report_finished(session, delivery)
                continue

            # One transaction for the whole group. Committing member-by-member
            # would let a crash mid-loop leave the rest `pending` after the
            # message had already gone out — and the next attempt would then
            # send those rules a second time.
            sent_at = datetime.now(UTC)
            for delivery, _text in members:
                _finish_sent(session, delivery, now=sent_at)
                sent_count += 1
            session.commit()
            messages += 1
            for delivery, _text in members:
                _report_finished(session, delivery)
            # Owner routing (F07, #260): each sent member whose rule notifies
            # owners gets its own follow-up with that member's items — one owner
            # email per rule delivery, not one per digest message — after the
            # commit, and never able to fail the digest (the helper swallows).
            for delivery, _text in members:
                _enqueue_owner_followup(session, delivery)

        # Drained only now, after every successful group has committed, so a
        # rollback here cannot touch a delivery that was actually sent.
        for failed_delivery, failure in prepare_failures:
            session.rollback()
            fresh = session.get(AlertDelivery, failed_delivery.id)
            if fresh is None:
                continue
            retrying = _finish_failed(fresh, failure)
            session.commit()
            if retrying:
                waiting.append((fresh.dispatch_attempts, failure))
                continue
            _report_finished(session, fresh)
            failed_count += 1

        if waiting:
            attempts, error = min(waiting, key=lambda member: member[0])
            raise _retry_later(attempts, error) from error
        return {
            "status": "sent",
            "messages": messages,
            "sent": sent_count,
            "failed": failed_count,
            "skipped": skipped_count,
        }
    finally:
        session.close()
