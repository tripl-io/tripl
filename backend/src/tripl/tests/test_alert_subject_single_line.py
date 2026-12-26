"""A newline in a rule or project name must not break email or ticket delivery.

Name validation only strips the ends, so ``"Checkout\\nDrops"`` is a legal rule
name. ``EmailMessage`` refuses a header containing a linefeed and Jira refuses a
multi-line summary, so every delivery for such a rule failed permanently.
"""

from __future__ import annotations

from email.message import EmailMessage
from types import SimpleNamespace
from typing import cast

import pytest

from tripl.alerting_validation import normalize_required_text
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.project import Project
from tripl.outbound import smtp
from tripl.outbound.smtp import EmailConfig
from tripl.worker.tasks.alerts_messages import _build_email_subject, _build_ticket_subject

_NAME = "Checkout\nDrops\r\nWeb"


def _stubs() -> tuple[AlertRule, Project, AlertDestination]:
    rule = cast(AlertRule, SimpleNamespace(name=_NAME))
    project = cast(Project, SimpleNamespace(name="Shop\nEU", slug="shop"))
    destination = cast(AlertDestination, SimpleNamespace(name="d"))
    return rule, project, destination


def test_validation_keeps_an_inner_newline() -> None:
    """The premise: the name reaches the subject builders as typed."""
    assert "\n" in normalize_required_text(_NAME, field_name="Rule name")


def test_the_default_email_subject_is_one_line() -> None:
    rule, project, destination = _stubs()
    subject = _build_email_subject(
        template=None,
        rule=rule,
        project=project,
        matched_count=1,
        destination=destination,
        message_format="plain",
    )
    assert subject == "[Shop EU] Checkout Drops Web — 1 alert(s)"
    EmailMessage()["Subject"] = subject


def test_the_ticket_title_is_one_line() -> None:
    rule, project, _destination = _stubs()
    title = _build_ticket_subject(rule=rule, project=project, matched_count=2)
    assert title == "[Shop EU] Checkout Drops Web — 2 alert(s)"


def test_the_email_sink_folds_a_multi_line_subject(monkeypatch: pytest.MonkeyPatch) -> None:
    """Digest and sunset mails build their own subjects; the sink is the backstop."""
    sent: list[EmailMessage] = []

    class _Client:
        def __init__(self, *_args: object, **_kwargs: object) -> None: ...

        def __enter__(self) -> _Client:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def starttls(self) -> None: ...

        def login(self, *_args: object) -> None: ...

        def send_message(self, msg: EmailMessage) -> dict[str, object]:
            sent.append(msg)
            return {}

    class _Module:
        SMTP = _Client
        SMTP_SSL = _Client

    monkeypatch.setattr(smtp, "smtplib", _Module)
    smtp.send(
        relay=EmailConfig(
            smtp_host="relay.example.com",
            smtp_port=25,
            smtp_username="",
            smtp_password="",
            smtp_security="none",
            smtp_from_address="",
        ),
        from_address="alerts@example.com",
        recipients=["alice@example.com"],
        subject="[Shop\nEU] Weekly digest",
        body="Body",
    )
    assert [msg["Subject"] for msg in sent] == ["[Shop EU] Weekly digest"]
