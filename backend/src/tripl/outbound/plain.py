"""One plain message through an alert destination's channel: not an alert delivery.

Several senders reach a destination's channel with no alert behind the message:
the destination's **Test** button (``services/alerting/alerting_test_send``), the weekly
plan digest and the sunset alert (``worker.tasks.alerts_digest``), and an
extension's own notices (the Enterprise escalations). All call
:func:`send_plain_message`, so a new channel, a changed validator or a
private-host re-check is written once. An alert delivery does not
come through here: ``alerts.send_alert_delivery`` threads Telegram replies,
records ticket ids and keys PagerDuty incidents per alert group, none of which
a plain message has.

Blocking (urllib, smtplib): from a request, call it through ``asyncio.to_thread``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields

from tripl.alert_channel_fields import CHANNEL_FIELD_BY_NAME, ChannelField
from tripl.alert_templates import ALERT_MESSAGE_FORMAT_PLAIN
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
from tripl.crypto import decrypt_value
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.outbound import channels, http, pagerduty, smtp, teams, trackers
from tripl.outbound.smtp import EmailConfig, email_sender_for, parse_email_recipients


def stored_channel_value(destination: AlertDestination, field: ChannelField) -> str | None:
    """What ``destination`` holds for ``field``, decrypted if it is a secret."""
    value: str | None = getattr(destination, field.column)
    if not field.secret:
        return value
    return decrypt_value(value) if value else None


@dataclass(frozen=True)
class ChannelTarget:
    """A destination's channel settings, secrets decrypted, no ORM object attached.

    A snapshot rather than the row: the send runs in a worker thread, where an
    instance bound to the request's AsyncSession would lazy-load from the wrong
    thread, and the Test button sends settings that were never saved.
    """

    destination_type: str
    destination_name: str
    webhook_url: str | None = None
    bot_token: str | None = None
    chat_id: str | None = None
    target_url: str | None = None
    webhook_header_name: str | None = None
    webhook_header_value: str | None = None
    email_recipients: str | None = None
    email_from_address: str | None = None
    jira_base_url: str | None = None
    jira_auth_email: str | None = None
    jira_api_token: str | None = None
    jira_project_key: str | None = None
    jira_issue_type: str | None = None
    linear_api_key: str | None = None
    linear_team_id: str | None = None
    linear_state_id: str | None = None
    linear_label_ids: str | None = None
    pagerduty_routing_key: str | None = None
    pagerduty_severity: str | None = None
    teams_webhook_url: str | None = None

    @classmethod
    def build(
        cls,
        destination_type: str,
        destination_name: str,
        value_of: Callable[[ChannelField], str | None],
    ) -> ChannelTarget:
        """A target whose every channel setting is ``value_of`` its field."""
        settings = [
            CHANNEL_FIELD_BY_NAME[item.name]
            for item in fields(cls)
            if item.name in CHANNEL_FIELD_BY_NAME
        ]
        return cls(
            destination_type=destination_type,
            destination_name=destination_name,
            **{field.name: value_of(field) for field in settings},
        )

    @classmethod
    def from_destination(cls, destination: AlertDestination) -> ChannelTarget:
        """``destination``'s stored settings, decrypted."""
        return cls.build(
            destination.type,
            destination.name,
            lambda field: stored_channel_value(destination, field),
        )


@dataclass(frozen=True)
class PlainMessage:
    """What one plain send says, in each channel's shape.

    Slack and Telegram send ``text``; email, Jira and Linear send ``subject``
    and ``text``. The other three take a body the caller builds, because each
    caller tells a receiver in its own terms what the message is.
    """

    subject: str
    text: str
    #: The JSON body a generic webhook receives.
    webhook_payload: Mapping[str, object]
    #: The Teams body, as ``teams.build_teams_plain_message`` builds it.
    teams_message: Mapping[str, object]
    #: PagerDuty Events v2 bodies, sent in order, WITHOUT ``routing_key``: the
    #: send adds the destination's, so a caller never handles the credential.
    pagerduty_events: Sequence[Mapping[str, object]]


def _send_slack(target: ChannelTarget, message: PlainMessage, _relay: EmailConfig | None) -> None:
    channels.send_slack_message(
        validate_slack_webhook_url(target.webhook_url or ""),
        message.text,
        message_format=ALERT_MESSAGE_FORMAT_PLAIN,
    )


def _send_telegram(
    target: ChannelTarget, message: PlainMessage, _relay: EmailConfig | None
) -> None:
    bot_token = validate_telegram_bot_token(target.bot_token or "")
    chat_id = validate_telegram_chat_id(target.chat_id)
    channels.send_telegram_message(
        bot_token, chat_id, message.text, message_format=ALERT_MESSAGE_FORMAT_PLAIN
    )


def _send_webhook(target: ChannelTarget, message: PlainMessage, _relay: EmailConfig | None) -> None:
    url = validate_webhook_target_url(target.target_url or "")
    # The DNS-rebinding re-check a delivery makes immediately before the
    # request; a plain send is an equally good way to reach 169.254.169.254.
    http.reject_private_target(url, field="Webhook target_url")
    channels.send_webhook_message(
        url,
        dict(message.webhook_payload),
        header_name=target.webhook_header_name,
        header_value=target.webhook_header_value,
    )


def _send_email(target: ChannelTarget, message: PlainMessage, relay: EmailConfig | None) -> None:
    if relay is None or not relay.smtp_host:
        raise ValueError(
            "Email destination is configured but SMTP is not — set SMTP_HOST "
            "(and SMTP_USERNAME/SMTP_PASSWORD if your relay requires auth)."
        )
    recipients = parse_email_recipients(validate_email_recipients(target.email_recipients))
    # The rule a delivery follows (critique #16): the override only on an own relay.
    from_address = email_sender_for(target.email_from_address, relay)
    if not from_address:
        raise ValueError("Email destination has no From: address and SMTP_FROM_ADDRESS is unset.")
    smtp.send(
        relay=relay,
        from_address=validate_sender_address(from_address),
        recipients=recipients,
        subject=message.subject,
        body=message.text,
    )


def _send_jira(target: ChannelTarget, message: PlainMessage, _relay: EmailConfig | None) -> None:
    base_url = validate_jira_base_url(target.jira_base_url)
    http.reject_private_target(base_url, field="Jira base_url")
    trackers.send_jira_issue(
        base_url=base_url,
        auth_email=validate_jira_auth_email(target.jira_auth_email),
        api_token=validate_jira_api_token(target.jira_api_token or ""),
        project_key=validate_jira_project_key(target.jira_project_key),
        issue_type=validate_jira_issue_type(target.jira_issue_type or "Task"),
        summary=message.subject,
        body_text=message.text,
    )


def _send_linear(target: ChannelTarget, message: PlainMessage, _relay: EmailConfig | None) -> None:
    trackers.send_linear_issue(
        api_key=validate_linear_api_key(target.linear_api_key or ""),
        team_id=validate_linear_team_id(target.linear_team_id),
        title=message.subject,
        body_text=message.text,
        state_id=target.linear_state_id,
        label_ids=(
            [label for label in target.linear_label_ids.split(",") if label]
            if target.linear_label_ids
            else None
        ),
    )


def _send_pagerduty(
    target: ChannelTarget, message: PlainMessage, _relay: EmailConfig | None
) -> None:
    routing_key = validate_pagerduty_routing_key(target.pagerduty_routing_key or "")
    for event in message.pagerduty_events:
        # The key last, so a body cannot aim the event at another service.
        pagerduty.send_pagerduty_event(
            {**event, "routing_key": routing_key}, routing_key=routing_key
        )


def _send_teams(target: ChannelTarget, message: PlainMessage, _relay: EmailConfig | None) -> None:
    url = validate_teams_webhook_url(target.teams_webhook_url or "")
    # The same DNS-rebinding re-check a delivery makes, as for the webhook.
    http.reject_private_target(url, field="Teams webhook_url")
    teams.send_teams_message(url, dict(message.teams_message))


_SENDERS: dict[
    AlertDestinationType, Callable[[ChannelTarget, PlainMessage, EmailConfig | None], None]
] = {
    AlertDestinationType.slack: _send_slack,
    AlertDestinationType.telegram: _send_telegram,
    AlertDestinationType.webhook: _send_webhook,
    AlertDestinationType.email: _send_email,
    AlertDestinationType.jira: _send_jira,
    AlertDestinationType.linear: _send_linear,
    AlertDestinationType.pagerduty: _send_pagerduty,
    AlertDestinationType.teams: _send_teams,
}


def send_plain_message(
    target: ChannelTarget, message: PlainMessage, *, relay: EmailConfig | None = None
) -> None:
    """Validate ``target``, re-check a free-form host, send ``message``; raise on any failure.

    The validators' messages come through as they are: the Test dialog shows
    them. ``relay`` is the SMTP relay of the organization that owns the
    destination's project; an email is refused without one. A ``demo_sink`` has
    no outside channel and is refused like an unknown type.

    Whether the message may leave at all is the caller's to decide first: the
    demo zero-egress rule (``services.alerting.guards.assert_egress_allowed``) and, where it
    applies, the destination's ``enabled`` switch, which the Test button
    deliberately ignores.
    """
    sender = _SENDERS.get(AlertDestinationType(target.destination_type))
    if sender is None:
        raise ValueError(f"Unsupported destination type {target.destination_type}")
    sender(target, message, relay)
