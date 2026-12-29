"""Email subject and Slack payload behaviour of ``alerts_digest._send_digest_to_destination``."""

from __future__ import annotations

import uuid

import pytest

import tripl.worker.app  # noqa: F401
from tripl.config import SMTP_SECURITY_STARTTLS
from tripl.crypto import encrypt_value
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.project import Project
from tripl.outbound.smtp import EmailConfig
from tripl.worker.tasks.alerts_digest import _send_digest_to_destination

_WEEKLY_SUBJECT = "[Checkout] Weekly tripl digest"

_SLACK_WEBHOOK = "https://hooks.slack.com/services/T00000000/B00000000/abcdefghijklmnop"


def _email_config() -> EmailConfig:
    return EmailConfig(
        smtp_host="relay.example.com",
        smtp_port=587,
        smtp_username="",
        smtp_password="",
        smtp_security=SMTP_SECURITY_STARTTLS,
        smtp_from_address="digests@example.com",
    )


def _project(name: str = "Checkout") -> Project:
    return Project(
        id=uuid.uuid4(),
        name=name,
        slug=f"{name.lower()}-{uuid.uuid4().hex[:8]}",
        description="",
        is_demo=False,
    )


def _email_destination(project_id: uuid.UUID) -> AlertDestination:
    return AlertDestination(
        id=uuid.uuid4(),
        project_id=project_id,
        type=AlertDestinationType.email.value,
        name="Ops Email",
        enabled=True,
        email_recipients="ops@example.com",
        email_from_address="alerts@example.com",
    )


def _slack_destination(project_id: uuid.UUID) -> AlertDestination:
    return AlertDestination(
        id=uuid.uuid4(),
        project_id=project_id,
        type=AlertDestinationType.slack.value,
        name="Ops Slack",
        enabled=True,
        webhook_url_encrypted=encrypt_value(_SLACK_WEBHOOK),
    )


def test_the_email_subject_names_the_project_and_the_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_send_digest_to_destination`` prefixes the title with ``[project]``."""
    sent: list[dict[str, object]] = []
    monkeypatch.setattr("tripl.outbound.smtp.send", lambda **kwargs: sent.append(kwargs))
    project = _project()

    _send_digest_to_destination(
        destination=_email_destination(project.id),
        message="Weekly tripl digest for Checkout",
        project=project,
        email_config=_email_config(),
    )

    assert len(sent) == 1
    assert sent[0]["subject"] == _WEEKLY_SUBJECT


def test_slack_gets_the_message_text_without_the_subject(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Slack destination posts only the message text."""
    posted: list[tuple[str, dict[str, object]]] = []
    mailed: list[dict[str, object]] = []
    project = _project()

    monkeypatch.setattr(
        "tripl.outbound.http.reject_private_target",
        lambda _url, *, field: None,
    )
    monkeypatch.setattr(
        "tripl.outbound.http.post_json", lambda url, body: posted.append((url, body))
    )
    monkeypatch.setattr("tripl.outbound.smtp.send", lambda **kwargs: mailed.append(kwargs))

    _send_digest_to_destination(
        destination=_slack_destination(project.id),
        message="Weekly tripl digest for Checkout",
        project=project,
        email_config=_email_config(),
    )

    assert mailed == [], "a Slack destination reached the email transport"
    assert posted == [
        (
            _SLACK_WEBHOOK,
            {
                "text": "Weekly tripl digest for Checkout",
                "mrkdwn": False,
            },
        )
    ]
