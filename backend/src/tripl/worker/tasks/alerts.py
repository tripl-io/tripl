import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, selectinload

from tripl import realtime
from tripl.alert_templates import (
    ALERT_MESSAGE_FORMAT_PLAIN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
    DEMO_SINK_LOCAL_NOTICE,
)
from tripl.alerting_matching import is_project_global_scope
from tripl.alerting_validation import (
    validate_email_recipients,
    validate_jira_api_token,
    validate_jira_auth_email,
    validate_jira_base_url,
    validate_jira_issue_type,
    validate_jira_project_key,
    validate_linear_api_key,
    validate_linear_team_id,
    validate_pagerduty_routing_key,
    validate_sender_address,
    validate_slack_webhook_url,
    validate_teams_webhook_url,
    validate_telegram_bot_token,
    validate_telegram_chat_id,
    validate_webhook_target_url,
)
from tripl.jobs.catalog import RESOLVE_PAGERDUTY_INCIDENTS, SEND_ALERT_DELIVERY
from tripl.jobs.db import _get_sync_session
from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_state import AlertRuleState
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.observability.metrics import alert_deliveries_total, alert_delivery_missing_items_total
from tripl.outbound import channels, http, smtp, trackers
from tripl.outbound.pagerduty import (
    DEDUP_KEYS_SNAPSHOT_KEY,
    RESOLVED_KEYS_SNAPSHOT_KEY,
    build_trigger_events,
    recorded_keys,
    send_pagerduty_event,
)
from tripl.outbound.smtp import EmailConfig, email_sender_for
from tripl.outbound.teams import build_teams_card_message, send_teams_message
from tripl.services.alerting.guards import (
    SendRefusedError,
    assert_destination_enabled,
    assert_destination_still_enabled,
    assert_egress_allowed,
    assert_retry_still_wanted,
    assert_rule_active,
    assert_rule_still_active,
)
from tripl.services.alerting.send_queue import MAX_DISPATCH_ATTEMPTS, STRANDED_DELIVERY_MINUTES
from tripl.services.orgs.active_org_scope import project_in_active_org
from tripl.services.settings import app_settings_service
from tripl.worker.exceptions import RetryTask
from tripl.worker.registry import worker_task
from tripl.worker.tasks import alert_owner_notify
from tripl.worker.tasks._errors import is_transient_send_error
from tripl.worker.tasks.alerts_digest import (
    check_deprecated_sunset_events,
    send_weekly_plan_digest,
)
from tripl.worker.tasks.alerts_messages import (
    _build_ai_explanation,
    _build_email_subject,
    _build_ticket_subject,
    _build_webhook_payload,
    _is_telegram_markdown_parse_error,
    _is_telegram_message_too_long_error,
    _render_delivery_message,
    build_render_request,
    split_telegram_messages,
)
from tripl.worker.tasks.alerts_pagerduty import resolve_incidents

logger = logging.getLogger(__name__)

_RETRY_BASE_SECONDS = 60.0
_RETRY_MAX_SECONDS = 600.0
# Creating a ticket is not idempotent: a timeout after the tracker accepted it
# leaves no external id, so only a person, who can check the tracker, retries.
_NEVER_RETRIED_CHANNELS = frozenset(
    {AlertDestinationType.jira.value, AlertDestinationType.linear.value}
)

# Load-bearing re-exports: ``TASK_MODULES`` in ``worker/app.py`` lists this module
# but not ``alerts_digest``, whose tasks register under
# ``tripl.worker.tasks.alerts.*`` names. Without the import above,
# ``COMMUNITY_SCHEDULES`` points at tasks no worker knows.
__all__ = [
    "check_deprecated_sunset_events",
    "resolve_pagerduty_incidents",
    "send_alert_delivery",
    "send_weekly_plan_digest",
]

# Ids of the AlertDeliveryItems already handed to Telegram, kept in the
# delivery's payload_snapshot. Telegram is the one channel whose delivery may
# take several messages, and the messages already accepted cannot be recalled —
# so what has reached the reader has to survive the failure of a later message,
# the failed status that follows it, and the retry after that.
TELEGRAM_DELIVERED_ITEM_IDS_KEY = "telegram_delivered_item_ids"

# How many Telegram messages of this delivery the reader has ACROSS attempts,
# kept in the same snapshot and written in the same commit as the ids above.
# It is not a resume point (see :func:`_read_delivered_item_ids`); the only
# thing it decides is where the "2/3" marker resumes counting.
TELEGRAM_PARTS_DELIVERED_KEY = "telegram_parts_delivered"


def _read_delivered_item_ids(payload_snapshot: object) -> set[uuid.UUID]:
    """Return item ids already delivered to Telegram by earlier attempts.

    Resumes by item id rather than part count because re-rendered items can pack
    into different message boundaries on retry. Unreadable values default to
    empty so items are never silently dropped.
    """
    if not isinstance(payload_snapshot, dict):
        return set()
    raw = payload_snapshot.get(TELEGRAM_DELIVERED_ITEM_IDS_KEY)
    if not isinstance(raw, list):
        return set()
    delivered: set[uuid.UUID] = set()
    for value in raw:
        try:
            delivered.add(uuid.UUID(str(value)))
        except AttributeError, TypeError, ValueError:
            logger.warning("Ignoring unreadable delivered item id %r", value)
    return delivered


def _read_delivered_part_count(payload_snapshot: object) -> int:
    """Return how many Telegram messages were actually accepted across attempts.

    Reads ``TELEGRAM_PARTS_DELIVERED_KEY`` rather than ``telegram_message_parts``
    (which is only the planned count). Defaults to 0 when absent or invalid so
    delivery proceeds even if the part marker is off.
    """
    if not isinstance(payload_snapshot, dict):
        return 0
    raw = payload_snapshot.get(TELEGRAM_PARTS_DELIVERED_KEY)
    # ``bool`` is an ``int`` subclass, and ``True`` would silently become an
    # offset of one.
    if not isinstance(raw, int) or isinstance(raw, bool) or raw < 0:
        return 0
    return raw


def _telegram_too_long_error(
    delivery: AlertDelivery, delivered_ids: set[uuid.UUID], parts_sent: int, cause: Exception
) -> ValueError:
    """Give both the primary and plain fallback loops the same useful failure."""
    return ValueError(
        "Telegram refused a message as too long. "
        f"{len(delivered_ids)} of {len(delivery.items)} items had already been sent, "
        f"{parts_sent} message(s) of them in this attempt. The refused message "
        "carries a single item and cannot be split further, so the rule's "
        "message template, that one item and any AI note exceed Telegram's "
        "4096-character limit together. Shorten the rule's templates."
    )


def _record_delivered_items(
    session: Session,
    delivery: AlertDelivery,
    *,
    payload_snapshot: dict[str, object],
    delivered_ids: set[uuid.UUID],
    items: list[AlertDeliveryItem],
) -> dict[str, object]:
    """Commit accepted Telegram item ids and part count before the next send.

    Commits per message so progress survives a later send error. Mutates
    ``delivered_ids`` in place to hold the cumulative delivery set, and returns
    a new snapshot dict so SQLAlchemy detects the column change and emits UPDATE.
    """
    delivered_ids.update(item.id for item in items)
    updated = {
        **payload_snapshot,
        TELEGRAM_DELIVERED_ITEM_IDS_KEY: sorted(str(item_id) for item_id in delivered_ids),
        # One call, one accepted message, so +1. Counted off the snapshot rather
        # than off ``delivered_ids`` because items per message vary and the
        # marker counts messages.
        TELEGRAM_PARTS_DELIVERED_KEY: _read_delivered_part_count(payload_snapshot) + 1,
    }
    delivery.payload_snapshot = updated
    session.commit()
    return updated


def _claim_delivery(session: Session, delivery: AlertDelivery, *, now: datetime) -> bool:
    """Take a single-flight lease on a pending delivery; return ``False`` if held.

    Uses a committed compare-and-set on ``claimed_at`` so concurrent retries or
    lease re-claims cannot double-send. Abandoned leases expire after
    ``STRANDED_DELIVERY_MINUTES``.
    """
    abandoned_before = now - timedelta(minutes=STRANDED_DELIVERY_MINUTES)
    claimed = int(
        getattr(
            session.execute(
                update(AlertDelivery)
                .where(
                    AlertDelivery.id == delivery.id,
                    AlertDelivery.status == AlertDeliveryStatus.pending.value,
                    or_(
                        AlertDelivery.claimed_at.is_(None),
                        AlertDelivery.claimed_at < abandoned_before,
                    ),
                )
                .values(claimed_at=now)
                .execution_options(synchronize_session=False)
            ),
            "rowcount",
            0,
        )
        or 0
    )
    session.commit()
    if claimed != 1:
        return False
    # ``synchronize_session=False`` leaves the loaded row's copy of the column
    # stale, and the release at the end of the attempt is an ORM assignment: if
    # the in-session value still read NULL, assigning NULL would look like no
    # change at all, emit no UPDATE, and leave a finished delivery holding a
    # lease for the rest of the horizon.
    delivery.claimed_at = now
    return True


#: Marker on a delivery's ``payload_snapshot``: the simulated first-attempt
#: failure of a flaky demo sink already happened, so the next attempt sends.
SIMULATED_FAILURE_SNAPSHOT_KEY = "simulated_failure_done"
#: Deliberately free of the network wording ``is_transient_send_error`` matches,
#: so it is never retried automatically: the demo's point is the Retry button.
SIMULATED_FAILURE_MESSAGE = (
    "Simulated failure (demo): the first attempt to this sink always fails — press Retry"
)


class SimulatedDemoSinkFailure(RuntimeError):
    """The deliberate first-attempt failure of a demo sink that simulates one."""


def _resolve_slack_webhook(destination: AlertDestination) -> str:
    try:
        return validate_slack_webhook_url(
            channels.decrypt_secret(destination.webhook_url_encrypted)
        )
    except ValueError as exc:
        raise ValueError(
            "Slack destination configuration is invalid. Update the webhook URL."
        ) from exc


def _resolve_email_context(
    session: Session,
    destination: AlertDestination,
) -> tuple[EmailConfig, list[str], str]:
    """Return SMTP config, recipients, and From address for an email destination.

    Uses the destination's project's organization SMTP relay.
    """
    email_config = app_settings_service.get_email_config_for_project_sync(
        session, destination.project_id
    )
    if not email_config.smtp_host:
        raise ValueError(
            "Email destination is configured but SMTP is not — set SMTP_HOST "
            "(and SMTP_USERNAME/SMTP_PASSWORD if your relay requires auth)."
        )
    try:
        recipients_csv = validate_email_recipients(destination.email_recipients)
    except ValueError as exc:
        raise ValueError(
            "Email destination configuration is invalid. Update the recipients list."
        ) from exc
    recipients = smtp.parse_email_recipients(recipients_csv)
    # Per-destination From override applies only on the organization's own relay.
    from_address = email_sender_for(destination.email_from_address, email_config)
    if not from_address:
        raise ValueError("Email destination has no From: address and SMTP_FROM_ADDRESS is unset.")
    try:
        # Use ``validate_sender_address`` rather than strict email validation so
        # display names like ``Tripl Alerts <no-reply@example.com>`` work here
        # just as they do in test-email diagnostics.
        from_address = validate_sender_address(from_address)
    except ValueError as exc:
        raise ValueError(
            "Email destination From: address is invalid. Update the override or SMTP_FROM_ADDRESS."
        ) from exc
    return email_config, recipients, from_address


def _stamp_rule_state(session: Session, delivery: AlertDelivery) -> None:
    """Record this delivery as the last notification for each item's scope."""
    for item in delivery.items:
        filters = [
            AlertRuleState.rule_id == delivery.rule_id,
            AlertRuleState.scope_type == item.scope_type,
            AlertRuleState.scope_ref == item.scope_ref,
        ]
        # Project-global scopes (``metric``, ``lifecycle``) store
        # ``scan_config_id=NULL``; filter explicitly for NULL so only the
        # project-global state row matches.
        if not is_project_global_scope(item.scope_type):
            filters.append(AlertRuleState.scan_config_id == delivery.scan_config_id)
        else:
            filters.append(AlertRuleState.scan_config_id.is_(None))
        # Iterate rather than ``scalar_one_or_none``: without
        # ``uq_alert_rule_state_metric_scope`` two rows with a NULL config can
        # exist. The message is already out, so raising here would mark the
        # delivery ``failed``, and Retry in the Inbox could send it twice.
        for state in session.execute(select(AlertRuleState).where(*filters)).scalars():
            state.last_notified_at = delivery.sent_at
            state.last_notified_delivery_id = delivery.id


def _finish_sent(session: Session, delivery: AlertDelivery, *, now: datetime) -> None:
    """Mark the attempt sent; the caller commits, then ``_report_finished``."""
    delivery.status = AlertDeliveryStatus.sent.value
    delivery.sent_at = now
    delivery.error_message = None
    # The attempt is over, so the lease goes with it.
    delivery.claimed_at = None
    _stamp_rule_state(session, delivery)


def _release_if_held(session: Session, delivery: AlertDelivery) -> bool:
    """Whether a claimed automatic retry goes back to waiting for its organization.

    ``dispatch_attempts`` already counts the attempt that will not run now, so
    it is given back: the reaper counts it again when it requeues the row once
    the organization is active.
    """
    if (
        delivery.dispatch_attempts == 0
        or session.scalar(
            select(Project.id).where(Project.id == delivery.project_id, project_in_active_org())
        )
        is not None
    ):
        return False
    delivery.dispatch_attempts -= 1
    delivery.claimed_at = None
    session.commit()
    return True


def _finish_failed(delivery: AlertDelivery, error: Exception) -> bool:
    """End a failed attempt; True means the row waits for a retry the caller must raise.

    The caller commits, then calls ``_report_finished`` for a delivery that is
    failed for good. A waiting one stays as it was and shows its last error.
    """
    delivery.error_message = str(error)
    # The next attempt must be able to claim the row at once.
    delivery.claimed_at = None
    if (
        delivery.channel not in _NEVER_RETRIED_CHANNELS
        and delivery.dispatch_attempts < MAX_DISPATCH_ATTEMPTS
        and not isinstance(error, SendRefusedError)
        and is_transient_send_error(delivery.error_message)
    ):
        delivery.dispatch_attempts += 1
        return True
    delivery.status = AlertDeliveryStatus.failed.value
    return False


def _retry_later(attempts: int, error: Exception) -> RetryTask:
    """Re-queue the send job for automatic attempt number ``attempts``."""
    countdown = min(_RETRY_BASE_SECONDS * 2 ** (attempts - 1), _RETRY_MAX_SECONDS)
    return RetryTask(error, countdown=countdown, max_retries=MAX_DISPATCH_ATTEMPTS)


def _report_finished(session: Session, delivery: AlertDelivery) -> None:
    """Count a committed final outcome and tell open tabs about it."""
    alert_deliveries_total.labels(status=delivery.status).inc()
    project = session.get(Project, delivery.project_id)
    if project is not None:
        realtime.publish_project_event(
            project.id,
            project.slug,
            realtime.EVENT_ACTIVITY_CREATED,
            {"delivery_id": str(delivery.id), "status": delivery.status},
        )


def _enqueue_owner_followup(session: Session, delivery: AlertDelivery) -> None:
    """Queue owner notifications for a committed sent delivery; never raises.

    Called after committing ``sent`` and on ``already_sent`` re-runs so a crash
    before queueing still notifies owners. Skips demo projects and rules with
    ``notify_owners`` disabled; must never raise into the send error handler.
    """
    try:
        rule = session.get(AlertRule, delivery.rule_id)
        if rule is None or not rule.notify_owners:
            return
        project = session.get(Project, delivery.project_id)
        if project is not None and project.is_demo:
            return
        alert_owner_notify.enqueue_owner_notifications(str(delivery.id))
    except Exception:  # the delivery is sent; the follow-up is best effort
        logger.exception("Could not queue the owner follow-up for delivery %s", delivery.id)


@worker_task(SEND_ALERT_DELIVERY, bind=True)
def send_alert_delivery(self: object, delivery_id: str) -> dict[str, object]:  # noqa: C901, PLR0915
    """Render and send a single alert delivery to its configured destination."""
    session = _get_sync_session()
    message_format: str | None = None
    rendered_message: str | None = None
    try:
        delivery = session.execute(
            select(AlertDelivery)
            .options(selectinload(AlertDelivery.items))
            .where(AlertDelivery.id == uuid.UUID(delivery_id))
        ).scalar_one_or_none()
        if delivery is None:
            raise ValueError(f"AlertDelivery {delivery_id} not found")

        # Idempotency: a child that dies after a successful send but before its
        # commit loses its lease, and the job is re-claimed. If the delivery already
        # committed as sent, treat the re-run as a no-op so we don't re-send the
        # message or create a duplicate ticket.
        if delivery.status == AlertDeliveryStatus.sent.value:
            # Enqueue owner follow-up in case the prior run died before queueing it.
            _enqueue_owner_followup(session, delivery)
            return {"status": "already_sent", "delivery_id": delivery_id}

        if not _claim_delivery(session, delivery, now=datetime.now(UTC)):
            logger.info(
                "Alert delivery %s is already being sent by another worker; skipping",
                delivery_id,
            )
            return {"status": "already_claimed", "delivery_id": delivery_id}

        if _release_if_held(session, delivery):
            return {"status": "held", "delivery_id": delivery_id}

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
            raise ValueError(f"AlertDelivery {delivery_id} is missing related objects")

        is_demo_project = project is not None and project.is_demo
        assert_egress_allowed(destination, project)
        # Pre-render check to skip AI and sparkline work when disabled; the
        # pre-egress re-read below catches toggles flipped during rendering.
        assert_destination_enabled(destination)
        assert_rule_active(rule)

        if delivery.matched_count and not delivery.items:
            logger.warning(
                "Alert delivery %s has matched_count=%d but no items; sending existing payload",
                delivery.id,
                delivery.matched_count,
            )
            alert_delivery_missing_items_total.inc()

        # Load all DB facts once so renders and Telegram plain fallback do not
        # re-query the database.
        request = build_render_request(
            session,
            delivery,
            destination=destination,
            rule=rule,
            scan_config=scan_config,
            project=project,
        )

        # Resume point for multi-message Telegram retries: render and send only
        # undelivered items, continuing the part marker from earlier attempts.
        already_delivered_ids = _read_delivered_item_ids(delivery.payload_snapshot)
        already_delivered_parts = _read_delivered_part_count(delivery.payload_snapshot)
        is_telegram_resume = destination.type == AlertDestinationType.telegram and bool(
            already_delivered_ids
        )
        # ``None`` renders the whole delivery.
        pending_items: list[AlertDeliveryItem] | None = None
        telegram_fully_delivered = False
        if is_telegram_resume:
            remaining_items = [
                item for item in delivery.items if item.id not in already_delivered_ids
            ]
            if remaining_items:
                pending_items = remaining_items
            else:
                # All items already landed before a crash; skip sending and mark
                # sent after re-rendering the full snapshot for the Inbox.
                telegram_fully_delivered = True

        # One LLM round-trip per delivery, reused by every render below. Off for a
        # demo project, whose deliveries stay local end to end, and on a resume:
        # the note rides on the first message only and the reader already has
        # that one. The earlier note stays in ``payload_snapshot``.
        ai_explanation: str | None = None
        if rule.ai_explanation_enabled and not is_demo_project and not is_telegram_resume:
            ai_explanation = _build_ai_explanation(request, session=session)

        text = _render_delivery_message(
            request, request.message_format, items=pending_items, ai_explanation=ai_explanation
        )
        message_format = request.message_format
        rendered_message = text
        payload_snapshot = (
            dict(delivery.payload_snapshot) if isinstance(delivery.payload_snapshot, dict) else {}
        )
        payload_snapshot["message_format"] = message_format
        payload_snapshot["rendered_message"] = text
        if ai_explanation:
            payload_snapshot["ai_explanation"] = ai_explanation
        delivery.payload_snapshot = payload_snapshot

        # Re-read toggles immediately before egress to close the window during
        # rendering and AI calls. Keep ``rendered_message`` set so a refusal
        # still records the body on the failed row for the Inbox.
        assert_destination_still_enabled(destination)
        assert_rule_still_active(rule)
        assert_retry_still_wanted(delivery)

        if destination.type == AlertDestinationType.slack:
            channels.send_slack_message(
                _resolve_slack_webhook(destination), text, message_format=message_format
            )
        elif destination.type == AlertDestinationType.telegram:
            try:
                bot_token = validate_telegram_bot_token(
                    channels.decrypt_secret(destination.bot_token_encrypted)
                )
                chat_id = validate_telegram_chat_id(destination.chat_id)
            except ValueError as exc:
                raise ValueError(
                    "Telegram destination configuration is invalid. "
                    "Update the bot token or chat id."
                ) from exc
            # Telegram is the one channel whose delivery is split into several
            # messages. Nothing is dropped to fit its limit
            # (website/docs/use/alerting.md): the items are packed into as many
            # messages as they take, each measured assembled and in Telegram's
            # own UTF-16 units.
            send_items = list(delivery.items) if pending_items is None else pending_items
            parts = (
                []
                if telegram_fully_delivered
                else split_telegram_messages(
                    request,
                    message_format,
                    message=text,
                    items=pending_items,
                    ai_explanation=ai_explanation,
                    # Zero on a first attempt. On a resume it is what keeps the
                    # marker continuous with the messages already on the
                    # reader's screen.
                    part_offset=already_delivered_parts,
                )
            )
            if len(parts) > 1:
                # This attempt's PLAN, written only when the plan runs to more
                # than one message. NOT the marker's offset — that is
                # TELEGRAM_PARTS_DELIVERED_KEY, written per message actually
                # accepted; this key is overwritten by every attempt and says
                # nothing about what reached the reader.
                payload_snapshot["telegram_message_parts"] = len(parts)
                delivery.payload_snapshot = payload_snapshot

            # Which items this attempt has put in front of the reader; combined
            # with the ids a previous attempt recorded, it is what the fallback
            # below must NOT re-send.
            delivered_items: list[AlertDeliveryItem] = []
            # Messages this attempt actually got into the chat. ``len(parts)`` is
            # the PLAN, so quoting it in a failure would send an operator looking
            # for messages that were never sent.
            parts_sent = 0
            try:
                for part_text, part_items in parts:
                    channels.send_telegram_message(
                        bot_token,
                        chat_id,
                        part_text,
                        message_format=message_format,
                    )
                    parts_sent += 1
                    delivered_items.extend(part_items)
                    payload_snapshot = _record_delivered_items(
                        session,
                        delivery,
                        payload_snapshot=payload_snapshot,
                        delivered_ids=already_delivered_ids,
                        items=part_items,
                    )
            except ValueError as exc:
                # Fall back to plain text on MarkdownV2 or HTML parse errors so
                # one malformed character does not fail the delivery repeatedly.
                if message_format in (
                    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
                    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
                ) and _is_telegram_markdown_parse_error(exc):
                    this_attempt_delivered_ids = {item.id for item in delivered_items}
                    remaining = [
                        item for item in send_items if item.id not in this_attempt_delivered_ids
                    ]
                    # The note went out with the first message; do not repeat it.
                    fallback_note = None if delivered_items else ai_explanation
                    fallback_format = ALERT_MESSAGE_FORMAT_PLAIN
                    fallback_text = _render_delivery_message(
                        request, fallback_format, items=remaining, ai_explanation=fallback_note
                    )
                    try:
                        fallback_parts = split_telegram_messages(
                            request,
                            fallback_format,
                            message=fallback_text,
                            items=remaining,
                            ai_explanation=fallback_note,
                            # Read from the running snapshot, so it includes the
                            # parts THIS attempt landed before the parse error: the
                            # messages that went out in MarkdownV2 are still in the
                            # chat, and the plain-text remainder continues their
                            # numbering instead of opening a second sequence.
                            part_offset=_read_delivered_part_count(payload_snapshot),
                        )
                        for part_text, part_items in fallback_parts:
                            channels.send_telegram_message(
                                bot_token,
                                chat_id,
                                part_text,
                                message_format=fallback_format,
                            )
                            parts_sent += 1
                            # A fallback can fail part-way through too.
                            delivered_items.extend(part_items)
                            payload_snapshot = _record_delivered_items(
                                session,
                                delivery,
                                payload_snapshot=payload_snapshot,
                                delivered_ids=already_delivered_ids,
                                items=part_items,
                            )
                    except ValueError as fallback_exc:
                        if _is_telegram_message_too_long_error(fallback_exc):
                            raise _telegram_too_long_error(
                                delivery, already_delivered_ids, parts_sent, fallback_exc
                            ) from fallback_exc
                        raise
                    # A fresh dict, not an in-place edit, for the same reason
                    # _record_delivered_items returns one: this snapshot may
                    # already be committed, and SQLAlchemy would compare the
                    # mutated object against itself and skip the UPDATE.
                    payload_snapshot = {
                        **payload_snapshot,
                        "requested_message_format": message_format,
                        "fallback_reason": "telegram_markdown_parse_error",
                        "message_format": fallback_format,
                        "rendered_message": fallback_text,
                    }
                    delivery.payload_snapshot = payload_snapshot
                    rendered_message = fallback_text
                    message_format = fallback_format
                elif _is_telegram_message_too_long_error(exc):
                    # ``already_delivered_ids`` is already the cumulative union
                    # across attempts; do not add ``delivered_items`` again.
                    # ``parts_sent`` counts messages accepted in this attempt only.
                    raise _telegram_too_long_error(
                        delivery, already_delivered_ids, parts_sent, exc
                    ) from exc
                else:
                    raise
        elif destination.type == AlertDestinationType.webhook:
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
            webhook_payload = _build_webhook_payload(
                delivery,
                destination=destination,
                rule=rule,
                scan_name=request.scan_name,
                project=project,
                message=text,
            )
            channels.send_webhook_message(
                target_url,
                webhook_payload,
                header_name=destination.webhook_header_name,
                header_value=header_value,
            )
        elif destination.type == AlertDestinationType.email:
            email_config, recipients, from_address = _resolve_email_context(session, destination)
            subject = _build_email_subject(
                template=destination.email_subject_template,
                rule=rule,
                project=project,
                matched_count=delivery.matched_count,
                destination=destination,
                message_format=message_format,
            )
            smtp.send(
                relay=email_config,
                from_address=from_address,
                recipients=recipients,
                subject=subject,
                body=text,
            )
        elif destination.type == AlertDestinationType.jira:
            try:
                base_url = validate_jira_base_url(destination.jira_base_url)
                auth_email = validate_jira_auth_email(destination.jira_auth_email)
                api_token = validate_jira_api_token(
                    channels.decrypt_secret(destination.jira_api_token_encrypted)
                )
                project_key = validate_jira_project_key(destination.jira_project_key)
                issue_type = validate_jira_issue_type(destination.jira_issue_type or "Task")
            except ValueError as exc:
                raise ValueError(
                    "Jira destination configuration is invalid. Update the base URL, "
                    "credentials, project key, or issue type."
                ) from exc
            # SSRF re-check at send time (DNS-rebinding defense).
            http.reject_private_target(base_url, field="Jira base_url")
            # Idempotency: if a previous attempt already created the ticket but
            # crashed before committing status=sent, the external id is recorded
            # in the snapshot — skip creation to avoid a duplicate ticket.
            if payload_snapshot.get("external_issue_id") or payload_snapshot.get(
                "external_issue_key"
            ):
                logger.info(
                    "Skipping Jira issue creation for delivery %s: already created (%s)",
                    delivery_id,
                    payload_snapshot.get("external_issue_key"),
                )
            else:
                summary = _build_ticket_subject(
                    rule=rule,
                    project=project,
                    matched_count=delivery.matched_count,
                )
                issue_id, issue_key = trackers.send_jira_issue(
                    base_url=base_url,
                    auth_email=auth_email,
                    api_token=api_token,
                    project_key=project_key,
                    issue_type=issue_type,
                    summary=summary,
                    body_text=text,
                )
                if issue_id is not None:
                    payload_snapshot["external_issue_id"] = issue_id
                if issue_key is not None:
                    payload_snapshot["external_issue_key"] = issue_key
                delivery.payload_snapshot = payload_snapshot
                # Persist the external id in its own commit, before the final
                # status=sent commit. If the worker is killed in the window
                # between ticket creation and that final commit, the recorded id
                # survives so the guard above skips re-creation on re-run.
                session.commit()
        elif destination.type == AlertDestinationType.linear:
            try:
                api_key = validate_linear_api_key(
                    channels.decrypt_secret(destination.linear_api_key_encrypted)
                )
                team_id = validate_linear_team_id(destination.linear_team_id)
            except ValueError as exc:
                raise ValueError(
                    "Linear destination configuration is invalid. Update the API key or team id."
                ) from exc
            # Idempotency: skip creation if a prior attempt already created the
            # ticket (id recorded in snapshot) but crashed before committing.
            if payload_snapshot.get("external_issue_id") or payload_snapshot.get(
                "external_issue_key"
            ):
                logger.info(
                    "Skipping Linear issue creation for delivery %s: already created (%s)",
                    delivery_id,
                    payload_snapshot.get("external_issue_key"),
                )
            else:
                label_ids = (
                    [lid for lid in destination.linear_label_ids.split(",") if lid]
                    if destination.linear_label_ids
                    else None
                )
                title = _build_ticket_subject(
                    rule=rule,
                    project=project,
                    matched_count=delivery.matched_count,
                )
                issue_id, identifier = trackers.send_linear_issue(
                    api_key=api_key,
                    team_id=team_id,
                    title=title,
                    body_text=text,
                    state_id=destination.linear_state_id,
                    label_ids=label_ids,
                )
                if issue_id is not None:
                    payload_snapshot["external_issue_id"] = issue_id
                if identifier is not None:
                    payload_snapshot["external_issue_key"] = identifier
                delivery.payload_snapshot = payload_snapshot
                # Persist the external id in its own commit, before the final
                # status=sent commit, so a crash in between can't create a
                # duplicate ticket on re-run (see the Jira branch above).
                session.commit()
        elif destination.type == AlertDestinationType.pagerduty:
            try:
                routing_key = validate_pagerduty_routing_key(
                    channels.decrypt_secret(destination.pagerduty_routing_key_encrypted)
                )
            except ValueError as exc:
                raise ValueError(
                    "PagerDuty destination configuration is invalid. Update the routing key."
                ) from exc
            events = build_trigger_events(
                delivery,
                destination=destination,
                rule=rule,
                project=project,
                routing_key=routing_key,
                structured_payload=_build_webhook_payload(
                    delivery,
                    destination=destination,
                    rule=rule,
                    scan_name=request.scan_name,
                    project=project,
                    message=text,
                ),
            )
            # One event per incident in the delivery, each committed as it is
            # accepted — the Jira/Linear idempotency pattern, per event rather
            # than per delivery because a delivery may page several incidents
            # and a crash after the second must not re-page the first.
            already_sent = recorded_keys(payload_snapshot, DEDUP_KEYS_SNAPSHOT_KEY)
            for dedup_key, event_body in events:
                if dedup_key in already_sent:
                    logger.info(
                        "Skipping PagerDuty event %s for delivery %s: already accepted",
                        dedup_key,
                        delivery_id,
                    )
                    continue
                send_pagerduty_event(event_body, routing_key=routing_key)
                already_sent = [*already_sent, dedup_key]
                # The resolve task may have written this row since it was read:
                # keep what it recorded. No autoflush, which would overwrite it.
                with session.no_autoflush:
                    stored = session.scalar(
                        select(AlertDelivery.payload_snapshot)
                        .where(AlertDelivery.id == delivery.id)
                        .with_for_update()
                    )
                payload_snapshot = {**payload_snapshot, DEDUP_KEYS_SNAPSHOT_KEY: already_sent}
                if resolved := recorded_keys(stored, RESOLVED_KEYS_SNAPSHOT_KEY):
                    payload_snapshot[RESOLVED_KEYS_SNAPSHOT_KEY] = resolved
                delivery.payload_snapshot = payload_snapshot
                session.commit()
        elif destination.type == AlertDestinationType.teams:
            try:
                teams_url = validate_teams_webhook_url(
                    channels.decrypt_secret(destination.teams_webhook_url_encrypted)
                )
            except ValueError as exc:
                raise ValueError(
                    "Microsoft Teams destination configuration is invalid. Update the webhook URL."
                ) from exc
            # SSRF re-check at send time (DNS-rebinding defense), as for the
            # generic webhook: the URL is free-form and operator-supplied.
            http.reject_private_target(teams_url, field="Teams webhook_url")
            send_teams_message(
                teams_url,
                build_teams_card_message(
                    delivery,
                    destination=destination,
                    rule=rule,
                    scan_name=request.scan_label,
                    project=project,
                    message=text,
                ),
            )
        elif destination.type == AlertDestinationType.demo_sink:
            # Local, zero-network sink for demo projects: stamp simulated markers
            # and fall through to ``_finish_sent`` so retry and simulate use the
            # same local path without outbound HTTP or SMTP.
            payload_snapshot["delivery_mode"] = "local_sink"
            payload_snapshot["is_local"] = True
            payload_snapshot["simulated"] = True
            payload_snapshot["local_notice"] = DEMO_SINK_LOCAL_NOTICE
            delivery.payload_snapshot = payload_snapshot
            if destination.simulate_first_attempt_failure and not payload_snapshot.get(
                SIMULATED_FAILURE_SNAPSHOT_KEY
            ):
                # The demo's "flaky" sink: the first attempt fails on purpose,
                # still without any network, so the demo shows a failed delivery
                # and a Retry that works. The except arm below records the
                # marker, which is what lets the next attempt through.
                raise SimulatedDemoSinkFailure(SIMULATED_FAILURE_MESSAGE)
        else:
            raise ValueError(f"Unsupported destination type {destination.type}")

        _finish_sent(session, delivery, now=datetime.now(UTC))
        session.commit()
        _report_finished(session, delivery)
        # Queue owner follow-up only after committing ``sent`` so failed
        # deliveries never email owners; helper skips demos and never raises.
        _enqueue_owner_followup(session, delivery)
        return {"status": "sent", "delivery_id": delivery_id}
    except Exception as exc:
        if isinstance(exc, SimulatedDemoSinkFailure):
            logger.info("Simulated demo sink failure for delivery %s", delivery_id)
        elif isinstance(exc, SendRefusedError):
            logger.info("Alert delivery %s: %s", delivery_id, exc)
        else:
            logger.exception("Failed to send alert delivery %s", delivery_id)
        session.rollback()
        # Read afresh under lock: the PagerDuty resolve task writes this
        # snapshot too.
        delivery = session.get(
            AlertDelivery, uuid.UUID(delivery_id), populate_existing=True, with_for_update=True
        )
        if delivery is not None:
            payload_snapshot = (
                dict(delivery.payload_snapshot)
                if isinstance(delivery.payload_snapshot, dict)
                else {}
            )
            if message_format is not None:
                payload_snapshot["message_format"] = message_format
            if rendered_message is not None:
                payload_snapshot["rendered_message"] = rendered_message
            if isinstance(exc, SimulatedDemoSinkFailure):
                payload_snapshot[SIMULATED_FAILURE_SNAPSHOT_KEY] = True
            if payload_snapshot:
                delivery.payload_snapshot = payload_snapshot
            retrying = _finish_failed(delivery, exc)
            session.commit()
            if retrying:
                raise _retry_later(delivery.dispatch_attempts, exc) from exc
            _report_finished(session, delivery)
        return {"status": "failed", "delivery_id": delivery_id, "error": str(exc)}
    finally:
        session.close()


@worker_task(RESOLVE_PAGERDUTY_INCIDENTS)
def resolve_pagerduty_incidents(
    project_id: str, correlation_group_ids: list[str]
) -> dict[str, object]:
    """Resolve PagerDuty incidents tripl just closed; best effort, never raises.

    Queued after close commits by ``send_queue.queue_pagerduty_resolves`` and
    its async twin (Inbox Resolve). See ``worker.tasks.alerts_pagerduty``.
    """
    session = _get_sync_session()
    try:
        counts = resolve_incidents(
            session,
            project_id=uuid.UUID(project_id),
            group_ids=[uuid.UUID(group_id) for group_id in correlation_group_ids],
        )
        return {"status": "done", **counts}
    except Exception as exc:  # the close is committed; this is a courtesy
        logger.exception("PagerDuty resolve failed for project %s", project_id)
        session.rollback()
        return {"status": "failed", "error": str(exc)}
    finally:
        session.close()
