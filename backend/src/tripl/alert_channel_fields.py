"""What each alert channel is configured with: one row per destination field.

The create, update and draft-test schemas, the row writes and the send target all
read this table, so a field added here is validated, stored, guarded and sent.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from tripl.alerting_validation import (
    DEFAULT_PAGERDUTY_SEVERITY,
    _validate_https_url,
    validate_email_recipients,
    validate_email_subject_template,
    validate_jira_api_token,
    validate_jira_auth_email,
    validate_jira_issue_type,
    validate_jira_project_key,
    validate_linear_api_key,
    validate_linear_label_ids,
    validate_linear_state_id,
    validate_linear_team_id,
    validate_pagerduty_routing_key,
    validate_pagerduty_severity,
    validate_sender_address,
    validate_slack_webhook_url,
    validate_telegram_bot_token,
    validate_telegram_chat_id,
    validate_webhook_header_name,
    validate_webhook_header_value,
)
from tripl.models.alert_destination import AlertDestinationType


@dataclass(frozen=True)
class ChannelField:
    name: str
    validate: Callable[[str | None], str | None]
    #: Write-only and stored encrypted. A null in a PATCH keeps the stored value.
    secret: bool = False
    #: The channel works without it. A null in a PATCH clears a plain optional
    #: field (back to ``default``); a null for a required one is ignored.
    optional: bool = False
    #: Stored when a create leaves the field out.
    default: str | None = None
    #: Set on a free-form URL: what the private-host refusal calls the field.
    url_label: str | None = None

    @property
    def column(self) -> str:
        return f"{self.name}_encrypted" if self.secret else self.name


def _free_url(
    name: str, label: str, *, secret: bool = False, strip_trailing_slash: bool = False
) -> ChannelField:
    """A URL whose host the caller chooses.

    ``validate`` checks the shape only. Pydantic validators run on the event
    loop, and the private-host check resolves DNS with no timeout, so the service
    runs that one in a thread before the write (``url_label``).
    """
    return ChannelField(
        name,
        partial(_validate_https_url, field=label, strip_trailing_slash=strip_trailing_slash),
        secret=secret,
        url_label=label,
    )


def _validate_from_override(value: str | None) -> str | None:
    """The From: override; blank means "use the global sender".

    Checked as the send path checks it, so a display name is kept. The address
    check does not cap the whole string: the schema fields carry the column width.
    """
    if value is None or not value.strip():
        return None
    return validate_sender_address(value)


CHANNEL_FIELDS: dict[str, tuple[ChannelField, ...]] = {
    AlertDestinationType.slack: (
        ChannelField("webhook_url", validate_slack_webhook_url, secret=True),
    ),
    AlertDestinationType.telegram: (
        ChannelField("bot_token", validate_telegram_bot_token, secret=True),
        ChannelField("chat_id", validate_telegram_chat_id),
    ),
    AlertDestinationType.webhook: (
        _free_url("target_url", "Webhook target_url", secret=True),
        ChannelField("webhook_header_name", validate_webhook_header_name, optional=True),
        ChannelField(
            "webhook_header_value", validate_webhook_header_value, secret=True, optional=True
        ),
    ),
    AlertDestinationType.email: (
        ChannelField("email_recipients", validate_email_recipients),
        ChannelField("email_from_address", _validate_from_override, optional=True),
        ChannelField("email_subject_template", validate_email_subject_template, optional=True),
    ),
    AlertDestinationType.jira: (
        _free_url("jira_base_url", "Jira base_url", strip_trailing_slash=True),
        ChannelField("jira_auth_email", validate_jira_auth_email),
        ChannelField("jira_api_token", validate_jira_api_token, secret=True),
        ChannelField("jira_project_key", validate_jira_project_key),
        ChannelField("jira_issue_type", validate_jira_issue_type, default="Task"),
    ),
    AlertDestinationType.linear: (
        ChannelField("linear_api_key", validate_linear_api_key, secret=True),
        ChannelField("linear_team_id", validate_linear_team_id),
        ChannelField("linear_state_id", validate_linear_state_id, optional=True),
        ChannelField("linear_label_ids", validate_linear_label_ids, optional=True),
    ),
    AlertDestinationType.pagerduty: (
        ChannelField("pagerduty_routing_key", validate_pagerduty_routing_key, secret=True),
        ChannelField(
            "pagerduty_severity",
            validate_pagerduty_severity,
            optional=True,
            default=DEFAULT_PAGERDUTY_SEVERITY,
        ),
    ),
    AlertDestinationType.teams: (_free_url("teams_webhook_url", "Teams webhook_url", secret=True),),
    AlertDestinationType.demo_sink: (),
}

CHANNEL_FIELD_BY_NAME: dict[str, ChannelField] = {
    field.name: field for fields in CHANNEL_FIELDS.values() for field in fields
}
