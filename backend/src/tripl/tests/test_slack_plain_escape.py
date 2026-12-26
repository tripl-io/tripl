"""Slack-bound text is escaped where the destination is known; other channels are not."""

from __future__ import annotations

from typing import Any

import pytest

from tripl.alert_templates import (
    ALERT_MESSAGE_FORMAT_PLAIN,
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
    escape_alert_link_url,
    escape_alert_value,
    escape_slack_plain_text,
    format_alert_link,
)
from tripl.outbound.channels import (
    send_slack_message,
    send_telegram_message,
    send_webhook_message,
)

_URL = "https://hooks.slack.com/services/T0/B0/xxxxxxxxxxxxxxxxxxxxxxxx"

Posted = list[tuple[str, dict[str, Any]]]


@pytest.fixture
def posted(monkeypatch: pytest.MonkeyPatch) -> Posted:
    posted: Posted = []

    def post_json(url: str, payload: dict[str, Any], *_a: Any, **_k: Any) -> None:
        posted.append((url, payload))

    monkeypatch.setattr("tripl.outbound.http.post_json", post_json)
    return posted


def test_plain_slack_message_escapes_control_characters(posted: Posted) -> None:
    send_slack_message(
        _URL, "ping <!channel> <@U123> a&b", message_format=ALERT_MESSAGE_FORMAT_PLAIN
    )
    assert posted == [
        (_URL, {"text": "ping &lt;!channel&gt; &lt;@U123&gt; a&amp;b", "mrkdwn": False})
    ]


def test_mrkdwn_slack_message_is_not_escaped_twice(posted: Posted) -> None:
    escaped = escape_alert_value("<!channel>", ALERT_MESSAGE_FORMAT_SLACK_MRKDWN)
    link = format_alert_link("x", "https://a.test/p", ALERT_MESSAGE_FORMAT_SLACK_MRKDWN)
    text = f"*{escaped}* {link}"
    send_slack_message(_URL, text, message_format=ALERT_MESSAGE_FORMAT_SLACK_MRKDWN)
    sent = posted[0][1]
    assert sent["text"] == text
    assert "&lt;!channel&gt;" in sent["text"]
    assert "&amp;" not in sent["text"]
    assert sent["mrkdwn"] is True


def test_slack_link_url_percent_encodes_pipe() -> None:
    url = "https://a.test/p?x=1|2&y=3"
    assert escape_alert_link_url(url, ALERT_MESSAGE_FORMAT_SLACK_MRKDWN) == (
        "https://a.test/p?x=1%7C2&amp;y=3"
    )
    link = format_alert_link("label", url, ALERT_MESSAGE_FORMAT_SLACK_MRKDWN)
    assert link == "<https://a.test/p?x=1%7C2&amp;y=3|label>"


def test_other_channels_receive_unchanged_text() -> None:
    assert escape_alert_value("<!channel> a&b", ALERT_MESSAGE_FORMAT_PLAIN) == "<!channel> a&b"
    assert escape_alert_link_url("https://a.test/?a=1|2", ALERT_MESSAGE_FORMAT_PLAIN) == (
        "https://a.test/?a=1|2"
    )
    assert escape_alert_link_url("https://a.test/?a=1|2&b", ALERT_MESSAGE_FORMAT_TELEGRAM_HTML) == (
        "https://a.test/?a=1|2&amp;b"
    )
    assert escape_slack_plain_text("plain") == "plain"


def test_escaped_plain_message_over_slacks_limit_is_shortened_at_a_line(posted: Posted) -> None:
    # 50 lines of 500 ampersands: 25k raw, 125k once escaped.
    text = "\n".join("&" * 500 for _ in range(50))
    send_slack_message(_URL, text, message_format=ALERT_MESSAGE_FORMAT_PLAIN)
    sent = posted[0][1]["text"]
    assert len(sent) <= 40_000
    assert sent.endswith("shortened to fit Slack's size limit)")
    body = sent.rsplit("\n", 1)[0]
    assert all(line == "&amp;" * 500 for line in body.splitlines())


def test_a_short_plain_message_is_not_shortened(posted: Posted) -> None:
    send_slack_message(_URL, "a < b", message_format=ALERT_MESSAGE_FORMAT_PLAIN)
    assert posted[0][1]["text"] == "a &lt; b"


def test_telegram_and_webhook_senders_pass_text_through_raw(posted: Posted) -> None:
    text = "<!channel> a&b"
    send_telegram_message("123:abc", "42", text, message_format=ALERT_MESSAGE_FORMAT_PLAIN)
    assert posted[0][1]["text"] == text

    send_webhook_message("https://a.test/h", {"text": text})
    assert posted[1][1] == {"text": text}
