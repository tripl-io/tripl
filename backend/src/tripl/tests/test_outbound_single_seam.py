"""Every channel leaves tripl through one replaceable transport.

``outbound.http`` for the web channels and ``outbound.smtp.send`` for mail: a
test that replaces those two has stopped everything, whichever channel sends.
"""

from __future__ import annotations

import pytest

from tripl.models.alert_destination import AlertDestinationType
from tripl.outbound.plain import ChannelTarget, PlainMessage, send_plain_message
from tripl.outbound.smtp import EmailConfig

RELAY = EmailConfig(
    smtp_host="relay.example.com",
    smtp_port=587,
    smtp_username="",
    smtp_password="",
    smtp_security="starttls",
    smtp_from_address="alerts@example.com",
)
MESSAGE = PlainMessage(
    subject="Subject",
    text="Body",
    webhook_payload={"message": "Body"},
    teams_message={"type": "message"},
    pagerduty_events=[{"event_action": "trigger", "dedup_key": "k"}],
)
SETTINGS: dict[AlertDestinationType, dict[str, str]] = {
    AlertDestinationType.slack: {"webhook_url": "https://hooks.slack.com/services/T0/B0/abcdef"},
    AlertDestinationType.telegram: {
        "bot_token": "123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ012345678",
        "chat_id": "42",
    },
    AlertDestinationType.webhook: {"target_url": "https://hooks.example.com/in"},
    AlertDestinationType.email: {"email_recipients": "ops@example.com"},
    AlertDestinationType.jira: {
        "jira_base_url": "https://acme.atlassian.net",
        "jira_auth_email": "bot@example.com",
        "jira_api_token": "jira-token-0123456789",
        "jira_project_key": "OPS",
    },
    AlertDestinationType.linear: {
        "linear_api_key": "lin_api_0123456789abcdef",
        "linear_team_id": "b7a5f3c1-0000-4000-8000-000000000000",
    },
    AlertDestinationType.pagerduty: {"pagerduty_routing_key": "R0uT1nGkEy0123456789abcdefABCDEF"},
    AlertDestinationType.teams: {
        "teams_webhook_url": "https://acme.webhook.office.com/webhookb2/x"
    },
}


@pytest.mark.parametrize("channel", list(AlertDestinationType))
def test_every_outside_channel_sends_through_the_outbound_seam(
    channel: AlertDestinationType, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def post(*_args: object, **_kwargs: object) -> None:
        seen.append("http")

    def post_with_status(*_args: object, **_kwargs: object) -> tuple[int, None]:
        seen.append("http")
        return 202, None

    monkeypatch.setattr("tripl.outbound.http.reject_private_target", lambda _url, *, field: None)
    monkeypatch.setattr("tripl.outbound.http.post_json", post)
    monkeypatch.setattr("tripl.outbound.http.post_json_with_status", post_with_status)
    monkeypatch.setattr("tripl.outbound.smtp.send", lambda **_kwargs: seen.append("smtp"))

    if channel is AlertDestinationType.demo_sink:
        with pytest.raises(ValueError, match="Unsupported destination type"):
            send_plain_message(
                ChannelTarget(destination_type=channel, destination_name="Ops"), MESSAGE
            )
        assert seen == []
        return

    target = ChannelTarget(destination_type=channel, destination_name="Ops", **SETTINGS[channel])  # type: ignore[arg-type]
    send_plain_message(target, MESSAGE, relay=RELAY)

    assert seen == ["smtp" if channel is AlertDestinationType.email else "http"]
