"""Slack, Telegram and generic webhook requests."""

from __future__ import annotations

from tripl.alert_templates import (
    ALERT_MESSAGE_FORMAT_SLACK_MRKDWN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
    ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2,
    escape_slack_plain_text,
)
from tripl.crypto import decrypt_value
from tripl.outbound import http


def decrypt_secret(encrypted: str | None) -> str:
    return decrypt_value(encrypted or "")


# Slack refuses a ``text`` field past this many characters rather than cutting
# it. Escaping ``&``, ``<`` and ``>`` can grow a message up to five times, so a
# plain message that fit before escaping may not after.
_SLACK_TEXT_MAX_CHARS = 40_000
_SLACK_SHORTENED_NOTE = "\n… (message shortened to fit Slack's size limit)"


def _fit_slack_text(text: str) -> str:
    """Shorten escaped plain text to Slack's limit at a line break, with a note.

    A shortened message that says so beats one Slack rejects whole and the
    worker only logs.
    """
    if len(text) <= _SLACK_TEXT_MAX_CHARS:
        return text
    budget = _SLACK_TEXT_MAX_CHARS - len(_SLACK_SHORTENED_NOTE)
    cut = text.rfind("\n", 0, budget)
    if cut <= 0:
        cut = budget
        # Never leave half an entity (``&am``) at the cut.
        amp = text.rfind("&", 0, cut)
        if amp != -1 and ";" not in text[amp:cut]:
            cut = amp
    return text[:cut] + _SLACK_SHORTENED_NOTE


def send_slack_message(
    webhook_url: str,
    text: str,
    *,
    message_format: str,
) -> None:
    mrkdwn = message_format == ALERT_MESSAGE_FORMAT_SLACK_MRKDWN
    if not mrkdwn:
        text = _fit_slack_text(escape_slack_plain_text(text))
    http.post_json(webhook_url, {"text": text, "mrkdwn": mrkdwn})


def send_telegram_message(
    bot_token: str,
    chat_id: str,
    text: str,
    *,
    message_format: str,
) -> None:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    body: dict[str, object] = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": True,
    }
    if message_format == ALERT_MESSAGE_FORMAT_TELEGRAM_HTML:
        body["parse_mode"] = "HTML"
    elif message_format == ALERT_MESSAGE_FORMAT_TELEGRAM_MARKDOWNV2:
        body["parse_mode"] = "MarkdownV2"
    http.post_json(url, body)


def send_webhook_message(
    target_url: str,
    payload: dict[str, object],
    *,
    header_name: str | None = None,
    header_value: str | None = None,
) -> None:
    headers: dict[str, str] | None = None
    if header_name and header_value is not None:
        headers = {header_name: header_value}
    http.post_json(target_url, payload, headers)
