"""NULL-scan alert deliveries across every outbound channel and API surface."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from tripl.alert_templates import PROJECT_WIDE_SCAN_LABEL
from tripl.config import SMTP_SECURITY_STARTTLS
from tripl.crypto import encrypt_value
from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.alert_owner_notification import AlertOwnerNotification
from tripl.models.alert_rule import AlertRule
from tripl.models.anomaly_scope_override import AnomalyScopeOverride
from tripl.models.domain_enums import MetricKind, MetricScopeType, MetricStatus, ScanInterval
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.organization import DEFAULT_ORG_ID, OrganizationMember
from tripl.models.project import Project
from tripl.models.project_member import ProjectMember
from tripl.models.user import User
from tripl.outbound.smtp import EmailConfig
from tripl.services.alerting import alerting_deliveries
from tripl.services.settings import app_settings_service
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.tasks import alert_digest_send, alert_owner_notify, alerts, alerts_messages

_BUCKET = datetime(2026, 8, 12, 10, 0, tzinfo=UTC)


def _destination_fields(channel: str) -> dict[str, object]:
    if channel == AlertDestinationType.slack.value:
        return {"webhook_url_encrypted": encrypt_value("https://hooks.slack.com/services/T1/B1/X1")}
    if channel == AlertDestinationType.telegram.value:
        return {
            "bot_token_encrypted": encrypt_value("123456:ABC_def"),
            "chat_id": "-100123456",
        }
    if channel == AlertDestinationType.webhook.value:
        return {"target_url_encrypted": encrypt_value("https://hooks.example.com/alerts")}
    if channel == AlertDestinationType.email.value:
        return {"email_recipients": "oncall@example.com"}
    if channel == AlertDestinationType.jira.value:
        return {
            "jira_base_url": "https://acme.atlassian.net",
            "jira_auth_email": "bot@example.com",
            "jira_api_token_encrypted": encrypt_value("jira-secret-token"),
            "jira_project_key": "OPS",
            "jira_issue_type": "Task",
        }
    if channel == AlertDestinationType.linear.value:
        return {
            "linear_api_key_encrypted": encrypt_value("lin_api_secret_token"),
            "linear_team_id": "team-123",
        }
    if channel == AlertDestinationType.pagerduty.value:
        return {
            "pagerduty_routing_key_encrypted": encrypt_value("a" * 32),
            "pagerduty_severity": "error",
        }
    if channel == AlertDestinationType.teams.value:
        return {
            "teams_webhook_url_encrypted": encrypt_value("https://example.webhook.office.com/hook"),
        }
    if channel == AlertDestinationType.demo_sink.value:
        return {}
    raise AssertionError(f"Unexpected channel: {channel}")


def _seed_null_delivery(
    session: Session,
    *,
    channel: str,
    is_demo: bool = False,
    digest: bool = False,
    notify_owners: bool = False,
    metric_id: uuid.UUID | None = None,
    scan_config_id: uuid.UUID | None = None,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    project = Project(
        id=uuid.uuid4(),
        name="Scanless Project",
        slug=f"scanless-{uuid.uuid4().hex[:8]}",
        description="",
        timezone="UTC",
        is_demo=is_demo,
    )
    session.add(project)
    session.flush()

    destination = AlertDestination(
        id=uuid.uuid4(),
        project_id=project.id,
        type=channel,
        name=f"{channel} dest",
        enabled=True,
        **_destination_fields(channel),
    )
    session.add(destination)
    session.flush()

    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name="Revenue spike",
        enabled=True,
        include_metrics=True,
        notify_owners=notify_owners,
        message_format="plain",
    )
    session.add(rule)
    session.flush()

    scope_ref = str(metric_id or uuid.uuid4())
    group_id = uuid.uuid4()
    delivery = AlertDelivery(
        id=uuid.uuid4(),
        project_id=project.id,
        scan_config_id=scan_config_id,
        scan_job_id=None,
        destination_id=destination.id,
        rule_id=rule.id,
        status=AlertDeliveryStatus.pending.value,
        channel=channel,
        matched_count=1,
        payload_snapshot={
            "project_slug": project.slug,
            "scan_name": None,
            "destination_name": destination.name,
            "rule_name": rule.name,
            "channel": channel,
            "matched_count": 1,
            **({"digest": True} if digest else {}),
        },
    )
    session.add(delivery)
    session.flush()
    session.add(
        AlertDeliveryItem(
            id=uuid.uuid4(),
            delivery_id=delivery.id,
            scope_type=MetricScopeType.metric.value,
            scope_ref=scope_ref,
            scope_name="Daily Revenue",
            bucket=_BUCKET,
            direction="spike",
            actual_count=500.0,
            expected_count=100.0,
            absolute_delta=400.0,
            percent_delta=400.0,
            correlation_group_id=group_id,
        )
    )
    session.commit()
    return project.id, delivery.id, group_id


def _stub_outbound(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    sent: dict[str, list[Any]] = {
        "post_json": [],
        "post_json_with_status": [],
        "smtp": [],
        "jira": [],
        "linear": [],
    }
    monkeypatch.setattr("tripl.outbound.http.reject_private_target", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        "tripl.outbound.http.post_json",
        lambda url, body, *_a, **_kw: sent["post_json"].append((url, body)),
    )
    monkeypatch.setattr(
        "tripl.outbound.http.post_json_with_status",
        lambda url, body, *_a, **_kw: (
            sent["post_json_with_status"].append((url, body)),
            (202, {}),
        )[1],
    )
    monkeypatch.setattr(
        "tripl.outbound.smtp.send",
        lambda **kw: sent["smtp"].append(kw),
    )
    monkeypatch.setattr(
        app_settings_service,
        "get_email_config_for_project_sync",
        lambda *_a, **_kw: EmailConfig(
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_username="",
            smtp_password="",
            smtp_from_address="alerts@example.com",
            smtp_security=SMTP_SECURITY_STARTTLS,
        ),
    )
    monkeypatch.setattr(
        "tripl.outbound.trackers.send_jira_issue",
        lambda **kw: (sent["jira"].append(kw), ("10001", "OPS-1"))[1],
    )
    monkeypatch.setattr(
        "tripl.outbound.trackers.send_linear_issue",
        lambda **kw: (sent["linear"].append(kw), ("lin-1", "OPS-2"))[1],
    )
    return sent


@pytest.mark.parametrize(
    "channel",
    [member.value for member in AlertDestinationType],
)
def test_every_channel_sends_a_null_scan_delivery_without_none_text(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    channel: str,
) -> None:
    sent = _stub_outbound(monkeypatch)
    with sync_session_factory() as session:
        _, delivery_id, _ = _seed_null_delivery(
            session,
            channel=channel,
            is_demo=channel == AlertDestinationType.demo_sink.value,
        )

    result = alerts.send_alert_delivery.run(str(delivery_id))
    assert result["status"] == "sent", result

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, delivery_id)
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.sent.value
        assert persisted.scan_config_id is None
        snapshot = persisted.payload_snapshot
        assert isinstance(snapshot, dict)
        rendered = str(snapshot["rendered_message"])
        assert PROJECT_WIDE_SCAN_LABEL in rendered
        assert "None" not in rendered

    if channel in (AlertDestinationType.slack.value, AlertDestinationType.telegram.value):
        assert len(sent["post_json"]) == 1
        _url, body = sent["post_json"][0]
        assert PROJECT_WIDE_SCAN_LABEL in body["text"]
        assert "None" not in body["text"]
    elif channel == AlertDestinationType.webhook.value:
        assert len(sent["post_json"]) == 1
        _url, body = sent["post_json"][0]
        assert body["scan"] == {"id": None, "name": None}
        assert PROJECT_WIDE_SCAN_LABEL in body["message"]
        assert "None" not in body["message"]
    elif channel == AlertDestinationType.email.value:
        assert len(sent["smtp"]) == 1
        mail = sent["smtp"][0]
        assert PROJECT_WIDE_SCAN_LABEL in mail["body"]
        assert "None" not in mail["body"]
        assert "None" not in mail["subject"]
    elif channel == AlertDestinationType.jira.value:
        assert len(sent["jira"]) == 1
        issue = sent["jira"][0]
        assert PROJECT_WIDE_SCAN_LABEL in issue["body_text"]
        assert "None" not in issue["body_text"]
        assert "None" not in issue["summary"]
    elif channel == AlertDestinationType.linear.value:
        assert len(sent["linear"]) == 1
        issue = sent["linear"][0]
        assert PROJECT_WIDE_SCAN_LABEL in issue["body_text"]
        assert "None" not in issue["body_text"]
        assert "None" not in issue["title"]
    elif channel == AlertDestinationType.pagerduty.value:
        assert len(sent["post_json_with_status"]) == 1
        _url, body = sent["post_json_with_status"][0]
        details = body["payload"]["custom_details"]
        assert details["scan"] == {"id": None, "name": None}
        assert PROJECT_WIDE_SCAN_LABEL in details["message"]
        assert "None" not in details["message"]
        assert "None" not in body["payload"]["summary"]
    elif channel == AlertDestinationType.teams.value:
        assert len(sent["post_json"]) == 1
        _url, body = sent["post_json"][0]
        card = body["attachments"][0]["content"]
        facts = next(item["facts"] for item in card["body"] if item["type"] == "FactSet")
        assert {"title": "Scan", "value": PROJECT_WIDE_SCAN_LABEL} in facts
        assert "None" not in json.dumps(card)


def test_digest_send_and_ai_prompt_accept_null_scan_and_missing_set_scan_still_fails(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = _stub_outbound(monkeypatch)
    prompts: list[str] = []
    monkeypatch.setattr(
        "tripl.services.ai.llm_service.complete",
        lambda _sys, user, **_kw: (prompts.append(user), "Revenue jumped.")[1],
    )
    with sync_session_factory() as session:
        _, digest_delivery_id, _ = _seed_null_delivery(
            session,
            channel=AlertDestinationType.slack.value,
            digest=True,
        )
        # Simulate a concurrent scan deletion between loading the delivery and
        # loading its ScanConfig by inserting a dangling scan_config_id with FKs off.
        session.execute(text("PRAGMA foreign_keys = OFF"))
        _, orphan_delivery_id, _ = _seed_null_delivery(
            session,
            channel=AlertDestinationType.slack.value,
            scan_config_id=uuid.uuid4(),
        )
        session.execute(text("PRAGMA foreign_keys = ON"))
        delivery = session.get(AlertDelivery, digest_delivery_id)
        assert delivery is not None
        destination = session.get(AlertDestination, delivery.destination_id)
        rule = session.get(AlertRule, delivery.rule_id)
        project = session.get(Project, delivery.project_id)
        assert destination is not None and rule is not None
        request = alerts_messages.build_render_request(
            session,
            delivery,
            destination=destination,
            rule=rule,
            scan_config=None,
            project=project,
        )
        explanation = alerts_messages._build_ai_explanation(request, session=session)

    assert explanation == "Revenue jumped."
    assert len(prompts) == 1
    assert f"Scan: {PROJECT_WIDE_SCAN_LABEL}" in prompts[0]
    assert "Scan: None" not in prompts[0]

    digest_result = alert_digest_send.send_alert_digest.run([str(digest_delivery_id)])
    assert digest_result["status"] == "sent"
    assert digest_result["sent"] == 1
    assert len(sent["post_json"]) == 1
    assert "None" not in sent["post_json"][0][1]["text"]

    # A non-NULL scan_config_id pointing at a deleted scan still fails with missing related objects.
    orphan_result = alerts.send_alert_delivery.run(str(orphan_delivery_id))
    assert orphan_result["status"] == "failed"
    assert "missing related objects" in str(orphan_result["error"])


def test_owner_notify_worker_sends_email_for_null_scan_delivery(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_emails: list[dict[str, object]] = []
    monkeypatch.setattr(
        app_settings_service,
        "get_email_config_sync",
        lambda *_a, **_kw: EmailConfig(
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_username="",
            smtp_password="",
            smtp_from_address="alerts@example.com",
            smtp_security=SMTP_SECURITY_STARTTLS,
        ),
    )
    monkeypatch.setattr(
        "tripl.outbound.smtp.send",
        lambda **kw: sent_emails.append(kw),
    )

    with sync_session_factory() as session:
        owner = User(
            id=uuid.uuid4(),
            email="metric-owner@example.com",
            name="Mina",
            password_hash="x",
        )
        session.add(owner)
        session.flush()
        metric_id = uuid.uuid4()
        project_id, delivery_id, _ = _seed_null_delivery(
            session,
            channel=AlertDestinationType.slack.value,
            notify_owners=True,
            metric_id=metric_id,
        )
        session.add(
            OrganizationMember(organization_id=DEFAULT_ORG_ID, user_id=owner.id, role="member")
        )
        session.add(ProjectMember(project_id=project_id, user_id=owner.id, role="editor"))
        session.add(
            MetricDefinition(
                id=metric_id,
                project_id=project_id,
                name="daily_revenue",
                display_name="Daily Revenue",
                kind=MetricKind.sql,
                config={"metric_sql": "SELECT 1", "time_column": "ts"},
                interval=ScanInterval.h1,
                status=MetricStatus.active,
                owner_id=owner.id,
            )
        )
        session.flush()
        delivery = session.get(AlertDelivery, delivery_id)
        assert delivery is not None
        delivery.status = AlertDeliveryStatus.sent.value
        delivery.sent_at = datetime.now(UTC)
        session.commit()

    result = alert_owner_notify.notify_owners.run(str(delivery_id))
    assert result["status"] == "done"
    assert result["sent"] == 1
    assert len(sent_emails) == 1
    assert sent_emails[0]["recipients"] == ["metric-owner@example.com"]
    assert "None" not in str(sent_emails[0]["body"])


@pytest.mark.asyncio
async def test_null_scan_delivery_works_in_inbox_list_detail_retry_owner_and_false_positive(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_emails: list[dict[str, object]] = []
    monkeypatch.setattr(
        app_settings_service,
        "get_email_config",
        lambda *_a, **_kw: _async_return(
            EmailConfig(
                smtp_host="smtp.example.com",
                smtp_port=587,
                smtp_username="",
                smtp_password="",
                smtp_from_address="alerts@example.com",
                smtp_security=SMTP_SECURITY_STARTTLS,
            )
        ),
    )
    monkeypatch.setattr("tripl.outbound.smtp.send", lambda **kw: sent_emails.append(kw))

    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "No Scan Metrics", "slug": "no-scan-metrics", "description": ""},
    )
    assert project_resp.status_code == 201, project_resp.text
    project_id = uuid.UUID(project_resp.json()["id"])

    group_id = uuid.uuid4()
    metric_id = uuid.uuid4()
    delivery_id = uuid.uuid4()
    bucket = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)

    async with TestSessionLocal() as session:
        owner = User(
            id=uuid.uuid4(),
            email="owner-api@example.com",
            name="Alex",
            password_hash="x",
        )
        session.add(owner)
        await session.flush()
        session.add(
            OrganizationMember(organization_id=DEFAULT_ORG_ID, user_id=owner.id, role="member")
        )
        session.add(ProjectMember(project_id=project_id, user_id=owner.id, role="editor"))
        metric = MetricDefinition(
            id=metric_id,
            project_id=project_id,
            name="net_revenue",
            display_name="Net Revenue",
            kind=MetricKind.sql,
            config={"metric_sql": "SELECT 1", "time_column": "ts"},
            interval=ScanInterval.h1,
            status=MetricStatus.active,
            owner_id=owner.id,
        )
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=project_id,
            type=AlertDestinationType.slack.value,
            name="Metrics Slack",
            enabled=True,
            webhook_url_encrypted=encrypt_value("https://hooks.slack.com/services/T1/B1/X1"),
        )
        session.add_all([metric, destination])
        await session.flush()
        rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            name="Metric Rule",
            enabled=True,
            include_metrics=True,
        )
        session.add(rule)
        await session.flush()
        session.add(
            MetricAnomaly(
                id=uuid.uuid4(),
                scan_config_id=None,
                scope_type=MetricScopeType.metric.value,
                scope_ref=str(metric_id),
                bucket=bucket,
                actual_count=500.0,
                expected_count=100.0,
                stddev=10.0,
                z_score=5.0,
                direction="spike",
            )
        )
        session.add(
            AlertDelivery(
                id=delivery_id,
                project_id=project_id,
                scan_config_id=None,
                scan_job_id=None,
                destination_id=destination.id,
                rule_id=rule.id,
                status=AlertDeliveryStatus.failed.value,
                channel=AlertDestinationType.slack.value,
                matched_count=1,
                error_message="temporary failure",
            )
        )
        await session.flush()
        session.add(
            AlertDeliveryItem(
                id=uuid.uuid4(),
                delivery_id=delivery_id,
                scope_type=MetricScopeType.metric.value,
                scope_ref=str(metric_id),
                scope_name="Net Revenue",
                bucket=bucket,
                direction="spike",
                actual_count=500.0,
                expected_count=100.0,
                absolute_delta=400.0,
                percent_delta=400.0,
                correlation_group_id=group_id,
            )
        )
        await session.commit()

    # List: total matches rows and scan fields are null.
    list_resp = await client.get("/api/v1/projects/no-scan-metrics/alert-deliveries")
    assert list_resp.status_code == 200, list_resp.text
    list_body = list_resp.json()
    assert list_body["total"] == len(list_body["items"]) == 1
    assert list_body["items"][0]["id"] == str(delivery_id)
    assert list_body["items"][0]["scan_config_id"] is None
    assert list_body["items"][0]["scan_name"] is None

    # Detail: scan fields are null and still_flagged checks the NULL-partition anomaly.
    detail_resp = await client.get(
        f"/api/v1/projects/no-scan-metrics/alert-deliveries/{delivery_id}"
    )
    assert detail_resp.status_code == 200, detail_resp.text
    detail_body = detail_resp.json()
    assert detail_body["scan_config_id"] is None
    assert detail_body["scan_name"] is None
    assert len(detail_body["items"]) == 1
    assert detail_body["items"][0]["still_flagged"] is True

    # Inbox list, single group, and open-incident badge count all see the NULL delivery.
    inbox_resp = await client.get("/api/v1/projects/no-scan-metrics/alert-inbox")
    assert inbox_resp.status_code == 200, inbox_resp.text
    inbox_body = inbox_resp.json()
    assert inbox_body["total"] == 1
    assert inbox_body["items"][0]["correlation_group_id"] == str(group_id)
    assert inbox_body["items"][0]["scan_names"] == []

    group_resp = await client.get(f"/api/v1/projects/no-scan-metrics/alert-inbox/{group_id}")
    assert group_resp.status_code == 200, group_resp.text
    assert group_resp.json()["scan_names"] == []

    async with TestSessionLocal() as session:
        counts = await alerting_deliveries.count_open_incidents(session, [project_id])
        assert counts == {project_id: 1}

    # Retry succeeds and returns the NULL-scan delivery detail.
    retry_resp = await client.post(
        f"/api/v1/projects/no-scan-metrics/alert-deliveries/{delivery_id}/retry"
    )
    assert retry_resp.status_code == 200, retry_resp.text
    assert retry_resp.json()["status"] == AlertDeliveryStatus.pending.value
    assert retry_resp.json()["scan_config_id"] is None
    assert retry_resp.json()["scan_name"] is None

    # Manual owner notification on the incident works without a scan.
    notify_resp = await client.post(
        f"/api/v1/projects/no-scan-metrics/alert-inbox/{group_id}/notify-owners"
    )
    assert notify_resp.status_code == 200, notify_resp.text
    assert len(notify_resp.json()["owners"]) == 1
    assert notify_resp.json()["owners"][0]["status"] == "sent"
    assert len(sent_emails) == 1
    assert "None" not in str(sent_emails[0]["body"])

    # False positive tightens the NULL-partition metric override.
    fp_resp = await client.post(
        f"/api/v1/projects/no-scan-metrics/alert-inbox/{group_id}/actions",
        json={"action": "false_positive"},
    )
    assert fp_resp.status_code == 200, fp_resp.text
    fp_body = fp_resp.json()
    assert fp_body["group"]["status"] == "false_positive"
    assert fp_body["overrides_written"] == 1

    async with TestSessionLocal() as session:
        override = await session.scalar(
            select(AnomalyScopeOverride).where(
                AnomalyScopeOverride.project_id == project_id,
                AnomalyScopeOverride.scope_type == MetricScopeType.metric.value,
                AnomalyScopeOverride.scope_ref == str(metric_id),
            )
        )
        assert override is not None
        assert override.scan_config_id is None
        owner_rows = (
            await session.scalars(
                select(AlertOwnerNotification).where(
                    AlertOwnerNotification.project_id == project_id
                )
            )
        ).all()
        assert len(owner_rows) == 1


async def _async_return(value: EmailConfig) -> EmailConfig:
    return value
