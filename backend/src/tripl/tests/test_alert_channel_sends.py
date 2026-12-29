"""``send_alert_delivery`` on every channel: format, failure, and a repeated run of the task."""

import base64
import json
import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.tests._catalog_seed import add_event
from tripl.tests._factories import make_alert_world, make_delivery, seed_delivery
from tripl.worker.tasks import alerts as alerts_task


@pytest.mark.parametrize(
    ("message_format", "expected_mrkdwn"),
    [
        ("plain", False),
        ("slack_mrkdwn", True),
    ],
)
def test_send_slack_message_sets_mrkdwn_per_format(
    monkeypatch: pytest.MonkeyPatch, message_format: str, expected_mrkdwn: bool
) -> None:
    """The Slack payload must honor message_format via the ``mrkdwn`` flag:
    plain disables Slack markup, slack_mrkdwn enables it."""
    from tripl.outbound import channels

    captured: dict[str, object] = {}

    def capture_post_json(url: str, body: dict[str, object]) -> None:
        captured["url"] = url
        captured["body"] = body

    monkeypatch.setattr("tripl.outbound.http.post_json", capture_post_json)
    channels.send_slack_message(
        "https://hooks.slack.com/services/T/B/sim",
        "hello",
        message_format=message_format,
    )
    body = captured["body"]
    assert isinstance(body, dict)
    assert body["text"] == "hello"
    assert body["mrkdwn"] is expected_mrkdwn


def test_delivery_errors_never_carry_the_destination_secret() -> None:
    """A failed delivery's error text reaches the API and the UI verbatim.

    Masking used to be a Telegram-shaped regex, so a Slack incoming-webhook URL
    — which IS the credential — was written to alert_deliveries.error_message in
    full and readable by any project member.
    """
    from tripl.outbound.http import _safe_url_for_error

    slack = "https://hooks.slack.com/services/T00000000/B00000000/abcdef123456SECRET"
    assert _safe_url_for_error(slack) == "https://hooks.slack.com"

    telegram = "https://api.telegram.org/bot123456:AAH-TOKEN/sendMessage"
    assert _safe_url_for_error(telegram) == "https://api.telegram.org"

    # Tokens hide in the query string just as often as in the path.
    webhook = "https://hooks.example.com/ingest?signature=deadbeef"
    assert _safe_url_for_error(webhook) == "https://hooks.example.com"

    # Nothing parseable: say so rather than echoing whatever was passed.
    assert _safe_url_for_error("not-a-url") == "the destination URL"


def test_send_alert_delivery_fails_with_invalid_stored_telegram_token(
    sync_session_factory,
) -> None:
    delivery_id = seed_delivery(
        sync_session_factory,
        channel="telegram",
        destination={"bot_token_encrypted": "123456:abc def"},
    )

    result = alerts_task.send_alert_delivery.run(delivery_id)

    assert result["status"] == "failed"
    assert "Telegram destination configuration is invalid" in result["error"]


def test_send_alert_delivery_renders_telegram_html_template(
    sync_session_factory,
    monkeypatch,
) -> None:
    sent_payload: dict[str, object] = {}

    delivery_id = seed_delivery(
        sync_session_factory,
        channel="telegram",
        rule={
            "message_template": "<b>Items</b>\n${items_text}",
            "items_template": (
                "<b>${scope_name}</b> ${actual_count}/${expected_count}"
                "${details_line}${monitoring_line}"
            ),
            "message_format": "telegram_html",
        },
        items=[
            {
                "scope_name": "purchase & success",
                "details_path": "https://app.example.com/details/1",
                "monitoring_path": "https://app.example.com/monitoring/1",
            }
        ],
    )

    def capture_post_json(url: str, body: dict[str, object]) -> None:
        sent_payload["url"] = url
        sent_payload["body"] = body

    monkeypatch.setattr("tripl.outbound.http.post_json", capture_post_json)

    result = alerts_task.send_alert_delivery.run(delivery_id)

    assert result["status"] == "sent"
    assert sent_payload["url"] == "https://api.telegram.org/bot123456:ABC_def/sendMessage"
    assert sent_payload["body"] == {
        "chat_id": "-100123",
        "text": (
            "<b>Items</b>\n"
            "<b>purchase &amp; success</b> 10/20\n"
            "  details: https://app.example.com/details/1\n"
            "  monitoring: https://app.example.com/monitoring/1"
        ),
        "disable_web_page_preview": True,
        "parse_mode": "HTML",
    }

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.sent.value
        assert persisted.error_message is None
        assert persisted.payload_snapshot is not None
        assert persisted.payload_snapshot["message_format"] == "telegram_html"
        assert persisted.payload_snapshot["rendered_message"] == (
            "<b>Items</b>\n"
            "<b>purchase &amp; success</b> 10/20\n"
            "  details: https://app.example.com/details/1\n"
            "  monitoring: https://app.example.com/monitoring/1"
        )


def test_send_alert_delivery_uses_default_template_for_selected_format(
    sync_session_factory,
    monkeypatch,
) -> None:
    sent_payload: dict[str, object] = {}

    delivery_id = seed_delivery(
        sync_session_factory,
        channel="telegram",
        project={"name": "Alert Runtime", "slug": "alert-runtime"},
        destination={"name": "Ops Bot"},
        rule={"message_template": None, "message_format": "telegram_html"},
        items=[
            {
                "scope_name": "purchase & success",
                "details_path": "https://app.example.com/details/1",
                "monitoring_path": "https://app.example.com/monitoring/1",
            }
        ],
    )

    def capture_post_json(url: str, body: dict[str, object]) -> None:
        sent_payload["url"] = url
        sent_payload["body"] = body

    monkeypatch.setattr("tripl.outbound.http.post_json", capture_post_json)

    result = alerts_task.send_alert_delivery.run(delivery_id)

    assert result["status"] == "sent"
    assert sent_payload["body"] == {
        "chat_id": "-100123",
        "text": (
            "<b>[tripl · Alert Runtime] 1 alerts</b>\n\n"
            "- purchase &amp; success arrived 50% less often than usual between 09:00 and 10:00.\n"
            "  Event purchase &amp; success: down, actual=10, expected=20, delta=10 (50.0%)\n"
            "  details: https://app.example.com/details/1\n"
            "  monitoring: https://app.example.com/monitoring/1\n\n"
            "Rule: <b>Main Rule</b> · Scan: <code>Runtime Scan</code> · "
            "Sent to telegram: Ops Bot\n\n"
            "tripl checks this project&#x27;s tracking plan against the events that arrive in "
            "the warehouse and posts here when something breaks. If you know the cause, an "
            "editor marks it on the incident in tripl, under Alerts."
        ),
        "disable_web_page_preview": True,
        "parse_mode": "HTML",
    }

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.payload_snapshot is not None
        assert persisted.payload_snapshot["message_format"] == "telegram_html"
        assert persisted.payload_snapshot["rendered_message"] == (
            "<b>[tripl · Alert Runtime] 1 alerts</b>\n\n"
            "- purchase &amp; success arrived 50% less often than usual between 09:00 and 10:00.\n"
            "  Event purchase &amp; success: down, actual=10, expected=20, delta=10 (50.0%)\n"
            "  details: https://app.example.com/details/1\n"
            "  monitoring: https://app.example.com/monitoring/1\n\n"
            "Rule: <b>Main Rule</b> · Scan: <code>Runtime Scan</code> · "
            "Sent to telegram: Ops Bot\n\n"
            "tripl checks this project&#x27;s tracking plan against the events that arrive in "
            "the warehouse and posts here when something breaks. If you know the cause, an "
            "editor marks it on the incident in tripl, under Alerts."
        )


def test_send_alert_delivery_persists_rendered_message_on_send_failure(
    sync_session_factory,
    monkeypatch,
) -> None:
    delivery_id = seed_delivery(
        sync_session_factory,
        channel="telegram",
        rule={
            "message_template": "[tripl] ${matched_count} alerts\n${items_text}",
            "message_format": "telegram_markdownv2",
        },
    )

    def fail_post_json(url: str, body: dict[str, object]) -> None:
        raise ValueError("HTTP 400 from https://api.telegram.org/bot***/sendMessage: Bad Request")

    monkeypatch.setattr("tripl.outbound.http.post_json", fail_post_json)

    result = alerts_task.send_alert_delivery.run(delivery_id)

    assert result["status"] == "failed"
    assert "Bad Request" in result["error"]

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.failed.value
        assert persisted.payload_snapshot is not None
        assert persisted.payload_snapshot["message_format"] == "telegram_markdownv2"
        assert isinstance(persisted.payload_snapshot.get("rendered_message"), str)
        assert persisted.payload_snapshot["rendered_message"]


def test_send_alert_delivery_falls_back_from_telegram_markdownv2_to_plain(
    sync_session_factory,
    monkeypatch,
) -> None:
    sent_payloads: list[dict[str, object]] = []

    delivery_id = seed_delivery(
        sync_session_factory,
        channel="telegram",
        rule={
            "message_template": "[tripl] ${matched_count} alerts\n${items_text}",
            "message_format": "telegram_markdownv2",
        },
    )

    def flaky_post_json(url: str, body: dict[str, object]) -> None:
        sent_payloads.append(body)
        if len(sent_payloads) == 1:
            raise ValueError(
                "HTTP 400 from https://api.telegram.org/bot***/sendMessage: "
                "Bad Request: can't parse entities: Character '-' is reserved "
                "and must be escaped with the preceding '\\'"
            )

    monkeypatch.setattr("tripl.outbound.http.post_json", flaky_post_json)

    # The sparkline/top-movers DB build must run ONCE even though we render the
    # message twice (MarkdownV2 then the plain fallback) — the fallback reuses
    # the loaded facts instead of re-querying.
    from tripl.worker.tasks import alerts_messages as alerts_messages_module

    real_build_context = alerts_messages_module.build_alert_item_context
    build_context_calls = 0

    def counting_build_context(*args: object, **kwargs: object) -> tuple[str, str]:
        nonlocal build_context_calls
        build_context_calls += 1
        return real_build_context(*args, **kwargs)

    monkeypatch.setattr(alerts_messages_module, "build_alert_item_context", counting_build_context)

    result = alerts_task.send_alert_delivery.run(delivery_id)

    assert build_context_calls == 1
    assert result["status"] == "sent"
    assert len(sent_payloads) == 2
    assert sent_payloads[0]["parse_mode"] == "MarkdownV2"
    assert "parse_mode" not in sent_payloads[1]
    assert sent_payloads[1]["text"] == (
        "[tripl] 1 alerts\n"
        "- purchase:success arrived 50% less often than usual between 09:00 and 10:00.\n"
        "  Event purchase:success: down, actual=10, expected=20, delta=10 (50.0%)"
    )

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.sent.value
        assert persisted.payload_snapshot is not None
        assert persisted.payload_snapshot["requested_message_format"] == "telegram_markdownv2"
        assert persisted.payload_snapshot["message_format"] == "plain"
        assert persisted.payload_snapshot["fallback_reason"] == "telegram_markdown_parse_error"


def test_send_alert_delivery_posts_generic_webhook(
    sync_session_factory,
    monkeypatch,
) -> None:
    sent: dict[str, object] = {}

    delivery_id = seed_delivery(
        sync_session_factory,
        channel="webhook",
        project={"name": "Alert Runtime", "slug": "alert-runtime"},
        destination={
            "webhook_header_name": "X-Webhook-Token",
            "webhook_header_value_encrypted": "secret-abc",
        },
    )

    def capture_post_json(url: str, body: dict[str, object], headers: dict[str, str] | None = None):
        sent["url"] = url
        sent["body"] = body
        sent["headers"] = headers

    monkeypatch.setattr("tripl.outbound.http.post_json", capture_post_json)

    result = alerts_task.send_alert_delivery.run(delivery_id)

    assert result["status"] == "sent"
    assert sent["url"] == "https://example.com/hook"
    assert sent["headers"] == {"X-Webhook-Token": "secret-abc"}
    body = sent["body"]
    assert isinstance(body, dict)
    assert body["matched_count"] == 1
    assert body["rule"]["name"] == "Main Rule"
    assert body["scan"]["name"] == "Runtime Scan"
    assert body["project"]["slug"] == "alert-runtime"
    assert len(body["items"]) == 1
    assert body["items"][0]["scope_name"] == "purchase:success"
    assert body["items"][0]["direction"] == "drop"
    assert isinstance(body["message"], str)
    assert "purchase:success" in body["message"]

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.sent.value
        assert persisted.error_message is None


@pytest.mark.asyncio
async def test_send_alert_delivery_attaches_top_movers_and_sparkline(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    sync_session_factory: sessionmaker[Session],
) -> None:
    """End-to-end: a real EventMetric + MetricBreakdownAnomaly history
    surface as ``trend:`` / ``movers:`` lines in the rendered Slack message.
    """
    from datetime import timedelta

    from tripl.models.event_metric import EventMetric
    from tripl.models.metric_breakdown_anomaly import MetricBreakdownAnomaly

    bucket = datetime(2026, 4, 11, 12, tzinfo=UTC)

    with sync_session_factory() as session:
        world = make_alert_world(
            session, channel="slack", scan={"app_version_column": "app_version"}
        )
        scan = world.scan
        event_id = add_event(session, world.project.id).id
        delivery = make_delivery(
            session,
            world,
            items=[
                {
                    "scope_ref": str(event_id),
                    "event_id": event_id,
                    "bucket": bucket,
                    "expected_count": 100,
                    "absolute_delta": 90,
                    "percent_delta": 90.0,
                }
            ],
        )
        # 6 historical buckets with rising counts → non-flat sparkline.
        for i, count in enumerate([10, 12, 15, 50, 80, 10]):
            session.add(
                EventMetric(
                    id=uuid.uuid4(),
                    scan_config_id=scan.id,
                    event_id=event_id,
                    event_type_id=None,
                    bucket=bucket - timedelta(hours=5 - i),
                    count=count,
                )
            )
        # One outsized breakdown anomaly at the same bucket → top mover.
        session.add(
            MetricBreakdownAnomaly(
                id=uuid.uuid4(),
                scan_config_id=scan.id,
                scope_type="event",
                scope_ref=str(event_id),
                event_id=event_id,
                event_type_id=None,
                bucket=bucket,
                breakdown_column="country",
                breakdown_value="RU",
                is_other=False,
                actual_count=1,
                expected_count=50.0,
                stddev=1.0,
                z_score=-12.0,
                direction="drop",
            )
        )
        # Legacy version markers must not leak into movers after this behavior
        # changes; version lifecycle is handled by release regressions instead.
        session.add(
            MetricBreakdownAnomaly(
                id=uuid.uuid4(),
                scan_config_id=scan.id,
                scope_type="event",
                scope_ref=str(event_id),
                event_id=event_id,
                event_type_id=None,
                bucket=bucket,
                breakdown_column="app_version",
                breakdown_value="2.10.0",
                is_other=False,
                actual_count=1,
                expected_count=100.0,
                stddev=1.0,
                z_score=-30.0,
                direction="drop",
            )
        )
        session.commit()
        delivery_id = str(delivery.id)

    sent_bodies: list[dict[str, object]] = []

    def capture_post_json(url: str, body: dict[str, object]) -> None:
        sent_bodies.append(body)

    monkeypatch.setattr("tripl.outbound.http.post_json", capture_post_json)

    result = alerts_task.send_alert_delivery.run(delivery_id)
    assert result["status"] == "sent"
    assert len(sent_bodies) == 1

    text = sent_bodies[0]["text"]
    assert isinstance(text, str)
    assert "movers: country=RU" in text
    assert "app_version" not in text
    assert "trend: " in text  # Sparkline rendered after `trend: ` label.


def _email_sender_with(monkeypatch: pytest.MonkeyPatch, refused: object):
    """``smtp.send`` bound to a fake SMTP returning ``refused``."""
    from tripl.outbound import smtp
    from tripl.outbound.smtp import EmailConfig

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: int = 10) -> None:
            pass

        def __enter__(self) -> FakeSMTP:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def starttls(self) -> None:
            pass

        def login(self, username: str, password: str) -> None:
            pass

        def send_message(self, msg) -> object:  # type: ignore[no-untyped-def]
            return refused

    class FakeSmtplib:
        SMTP = FakeSMTP
        SMTP_SSL = FakeSMTP

    monkeypatch.setattr(smtp, "smtplib", FakeSmtplib)

    def send() -> None:
        smtp.send(
            relay=EmailConfig(
                smtp_host="smtp.example.com",
                smtp_port=587,
                smtp_username="",
                smtp_password="",
                smtp_security="none",
                smtp_from_address="",
            ),
            from_address="alerts@example.com",
            recipients=["alice@example.com", "bob@example.com", "carol@example.com"],
            subject="Subject",
            body="Body",
        )

    return send


def test_email_partial_recipient_refusal_is_not_a_successful_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """smtplib only raises when EVERY recipient is refused.

    The partial-refusal dict used to be discarded, so a mail that reached one of
    three people was stored and shown as "sent".
    """
    send = _email_sender_with(
        monkeypatch,
        {
            "bob@example.com": (550, b"No such user"),
            "carol@example.com": (552, b"Mailbox full"),
        },
    )

    with pytest.raises(ValueError, match="refused 2 of 3") as error:
        send()

    # The Audit view shows this string, so it has to name who missed out.
    assert "bob@example.com" in str(error.value)
    assert "carol@example.com" in str(error.value)
    assert "alice@example.com" not in str(error.value)


@pytest.mark.parametrize("refused", [{}, None])
def test_email_send_succeeds_when_nothing_is_refused(
    monkeypatch: pytest.MonkeyPatch, refused: object
) -> None:
    # ``None`` covers SMTP stand-ins whose send_message returns nothing.
    _email_sender_with(monkeypatch, refused)()


def test_send_alert_delivery_sends_email(monkeypatch, sync_session_factory) -> None:
    sent_messages: list[dict[str, object]] = []

    delivery_id = seed_delivery(
        sync_session_factory,
        channel="email",
        project={"name": "Alert Runtime", "slug": "alert-runtime"},
        destination={"email_recipients": "alice@example.com, bob@example.com"},
    )

    # Fake SMTP client — captures the EmailMessage that send_message would ship.
    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: int = 10) -> None:
            sent_messages.append({"connect_host": host, "connect_port": port})

        def __enter__(self) -> FakeSMTP:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def starttls(self) -> None:
            sent_messages.append({"event": "starttls"})

        def login(self, username: str, password: str) -> None:
            sent_messages.append({"event": "login", "username": username})

        def send_message(self, msg) -> None:  # type: ignore[no-untyped-def]
            sent_messages.append(
                {
                    "event": "send",
                    "From": msg["From"],
                    "To": msg["To"],
                    "Subject": msg["Subject"],
                    "body": msg.get_content(),
                }
            )

    from tripl.config import SMTP_SECURITY_STARTTLS
    from tripl.config import settings as live_settings

    fake_smtplib = type("FakeSmtplibModule", (), {"SMTP": FakeSMTP})
    monkeypatch.setattr("tripl.outbound.smtp.smtplib", fake_smtplib)
    monkeypatch.setattr(live_settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(live_settings, "smtp_port", 587)
    monkeypatch.setattr(live_settings, "smtp_username", "tripl-bot")
    monkeypatch.setattr(live_settings, "smtp_password", "hunter2")
    monkeypatch.setattr(live_settings, "smtp_security", SMTP_SECURITY_STARTTLS)
    monkeypatch.setattr(live_settings, "smtp_from_address", "alerts@tripl-app.io")

    result = alerts_task.send_alert_delivery.run(delivery_id)
    assert result["status"] == "sent"

    # Connect → TLS → login → send.
    events = [m.get("event") for m in sent_messages if "event" in m]
    assert events == ["starttls", "login", "send"]
    send_event = next(m for m in sent_messages if m.get("event") == "send")
    assert send_event["From"] == "alerts@tripl-app.io"
    assert send_event["To"] == "alice@example.com, bob@example.com"
    # Default subject: "[<project>] <rule> — N alert(s)"
    assert send_event["Subject"] == "[Alert Runtime] Main Rule — 1 alert(s)"
    body = send_event["body"]
    assert isinstance(body, str)
    assert "purchase:success" in body

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.sent.value


def test_send_alert_delivery_email_fails_without_smtp(monkeypatch, sync_session_factory) -> None:
    """Destination exists but SMTP is unconfigured → delivery is marked failed
    with an actionable error message (rather than crashing the worker)."""

    delivery_id = seed_delivery(
        sync_session_factory,
        channel="email",
        items=[],
        payload_snapshot=None,
    )

    from tripl.config import settings as live_settings

    monkeypatch.setattr(live_settings, "smtp_host", "")

    result = alerts_task.send_alert_delivery.run(delivery_id)
    assert result["status"] == "failed"
    assert "SMTP" in result["error"]

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.failed.value
        assert persisted.error_message is not None
        assert "SMTP" in persisted.error_message


def test_send_alert_delivery_creates_jira_issue(monkeypatch, sync_session_factory) -> None:
    sent: dict[str, object] = {}

    delivery_id = seed_delivery(
        sync_session_factory,
        channel="jira",
    )

    def capture_post_json(url: str, body: dict[str, object], headers: dict[str, str] | None = None):
        sent["url"] = url
        sent["body"] = body
        sent["headers"] = headers

    monkeypatch.setattr("tripl.outbound.http.post_json", capture_post_json)

    result = alerts_task.send_alert_delivery.run(delivery_id)
    assert result["status"] == "sent"

    assert sent["url"] == "https://example.atlassian.net/rest/api/3/issue"
    headers = sent["headers"]
    assert isinstance(headers, dict)
    # Basic auth header is base64("email:token").
    assert headers["Authorization"].startswith("Basic ")
    expected_creds = base64.b64encode(b"alice@example.com:api-token-1").decode()
    assert headers["Authorization"] == f"Basic {expected_creds}"
    body = sent["body"]
    assert isinstance(body, dict)
    fields = body["fields"]
    assert isinstance(fields, dict)
    assert fields["project"] == {"key": "ENG"}
    assert fields["issuetype"] == {"name": "Task"}
    assert "Main Rule" in fields["summary"]
    description = fields["description"]
    assert isinstance(description, dict)
    assert description["type"] == "doc"
    # Body has paragraphs; render text contains the scope name.
    rendered = json.dumps(description)
    assert "purchase:success" in rendered

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.sent.value


def test_send_alert_delivery_creates_linear_issue(monkeypatch, sync_session_factory) -> None:
    sent: dict[str, object] = {}

    delivery_id = seed_delivery(
        sync_session_factory,
        channel="linear",
        destination={"linear_state_id": "state-backlog", "linear_label_ids": "label-1,label-2"},
    )

    def capture_post_json(url: str, body: dict[str, object], headers: dict[str, str] | None = None):
        sent["url"] = url
        sent["body"] = body
        sent["headers"] = headers

    monkeypatch.setattr("tripl.outbound.http.post_json", capture_post_json)

    result = alerts_task.send_alert_delivery.run(delivery_id)
    assert result["status"] == "sent"

    assert sent["url"] == "https://api.linear.app/graphql"
    headers = sent["headers"]
    assert isinstance(headers, dict)
    assert headers["Authorization"] == "lin_api_xyz"
    body = sent["body"]
    assert isinstance(body, dict)
    assert "mutation IssueCreate" in body["query"]
    variables = body["variables"]
    assert isinstance(variables, dict)
    input_payload = variables["input"]
    assert isinstance(input_payload, dict)
    assert input_payload["teamId"] == "team-eng-1"
    assert input_payload["stateId"] == "state-backlog"
    assert input_payload["labelIds"] == ["label-1", "label-2"]
    assert "Main Rule" in input_payload["title"]
    assert "purchase:success" in input_payload["description"]

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.sent.value


def test_send_alert_delivery_is_idempotent_on_resend(monkeypatch, sync_session_factory) -> None:
    """With task_acks_late a sent-then-crashed task gets re-queued. The second
    run must be a no-op: no second outbound call, status stays sent."""
    call_count = {"n": 0}

    delivery_id = seed_delivery(
        sync_session_factory,
        channel="jira",
    )

    def counting_post_json(
        url: str, body: dict[str, object], headers: dict[str, str] | None = None
    ):
        call_count["n"] += 1
        return {"id": "10001", "key": "ENG-1"}

    # No-op the SSRF send-time re-check so the test doesn't hit real DNS.
    monkeypatch.setattr("tripl.outbound.http.reject_private_target", lambda url, *, field: None)
    monkeypatch.setattr("tripl.outbound.http.post_json", counting_post_json)

    first = alerts_task.send_alert_delivery.run(delivery_id)
    assert first["status"] == "sent"
    assert call_count["n"] == 1

    # Re-run (simulating an acks_late re-queue) — must be a no-op.
    second = alerts_task.send_alert_delivery.run(delivery_id)
    assert second["status"] == "already_sent"
    assert call_count["n"] == 1  # no second outbound HTTP call

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.sent.value
        assert persisted.payload_snapshot["external_issue_key"] == "ENG-1"
        assert persisted.payload_snapshot["external_issue_id"] == "10001"


def test_send_alert_delivery_skips_ticket_creation_when_external_id_present(
    monkeypatch, sync_session_factory
) -> None:
    """Crash window: a prior attempt created the Jira ticket and committed its
    external id into payload_snapshot, but was killed before status=sent. On
    re-run the delivery is still `pending`, so the status guard does not fire —
    the external-id guard must, skipping creation to avoid a duplicate ticket."""
    call_count = {"n": 0}

    # Still pending, but external id already recorded from the prior attempt.
    delivery_id = seed_delivery(
        sync_session_factory,
        channel="jira",
        payload_snapshot={"external_issue_id": "10001", "external_issue_key": "ENG-1"},
    )

    def counting_post_json(
        url: str, body: dict[str, object], headers: dict[str, str] | None = None
    ):
        call_count["n"] += 1
        return {"id": "20002", "key": "ENG-2"}

    monkeypatch.setattr("tripl.outbound.http.reject_private_target", lambda url, *, field: None)
    monkeypatch.setattr("tripl.outbound.http.post_json", counting_post_json)

    result = alerts_task.send_alert_delivery.run(delivery_id)

    assert result["status"] == "sent"
    assert call_count["n"] == 0  # no ticket creation — guard skipped it

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.sent.value
        # Original id preserved, not overwritten by a new creation.
        assert persisted.payload_snapshot["external_issue_key"] == "ENG-1"
