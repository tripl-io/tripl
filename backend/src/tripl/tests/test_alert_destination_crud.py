"""Alert destinations: validation, secret masking, the URL guard, test sends and the card."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.alert_delivery import AlertDelivery
from tripl.models.project import Project
from tripl.tests._alert_world import _seed_slack_destination_with_rule
from tripl.tests.conftest import TestSessionLocal


@pytest.mark.asyncio
async def test_alerting_destination_rule_crud_and_secret_masking(client: AsyncClient) -> None:
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Alerting Project", "slug": "alerting-project", "description": ""},
    )
    assert project_resp.status_code == 201

    event_type_resp = await client.post(
        "/api/v1/projects/alerting-project/event-types",
        json={"name": "track", "display_name": "Track"},
    )
    assert event_type_resp.status_code == 201
    event_type_id = event_type_resp.json()["id"]

    field_resp = await client.post(
        f"/api/v1/projects/alerting-project/event-types/{event_type_id}/fields",
        json={
            "name": "name",
            "display_name": "Name",
            "field_type": "string",
            "is_required": True,
        },
    )
    assert field_resp.status_code == 201
    field_id = field_resp.json()["id"]

    event_resp = await client.post(
        "/api/v1/projects/alerting-project/events",
        json={
            "event_type_id": event_type_id,
            "name": "purchase:success",
            "field_values": [{"field_definition_id": field_id, "value": "purchase:success"}],
        },
    )
    assert event_resp.status_code == 201
    event_id = event_resp.json()["id"]

    destination_resp = await client.post(
        "/api/v1/projects/alerting-project/alert-destinations",
        json={
            "type": "slack",
            "name": "Main Slack",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T000/B000/XXX",
        },
    )
    assert destination_resp.status_code == 201
    destination = destination_resp.json()
    assert destination["type"] == "slack"
    assert destination["webhook_set"] is True
    assert "webhook_url" not in destination
    destination_id = destination["id"]

    rule_resp = await client.post(
        f"/api/v1/projects/alerting-project/alert-destinations/{destination_id}/rules",
        json={
            "name": "Main Rule",
            "enabled": True,
            "include_project_total": True,
            "include_event_types": True,
            "include_events": True,
            "notify_on_spike": True,
            "notify_on_drop": False,
            "min_percent_delta": 15,
            "min_absolute_delta": 5,
            "min_expected_count": 10,
            "cooldown_minutes": 60,
            "message_format": "slack_mrkdwn",
            "message_template": "*Matched:* ${matched_count}\n${items_text}",
            "items_template": "*${scope_name}* ${actual_count}/${expected_count}",
            "filters": [
                {"field": "event_type", "operator": "not_in", "values": [event_type_id]},
                {"field": "event", "operator": "not_in", "values": [event_id]},
            ],
        },
    )
    assert rule_resp.status_code == 201
    rule = rule_resp.json()
    assert rule["confirm_hourly_anomalies"] is False
    url = (
        f"/api/v1/projects/alerting-project/alert-destinations/{destination_id}/rules/{rule['id']}"
    )
    assert (await client.patch(url, json={"confirm_hourly_anomalies": None})).status_code == 422
    changed = await client.patch(url, json={"confirm_hourly_anomalies": True})
    assert changed.status_code == 200
    assert changed.json()["confirm_hourly_anomalies"] is True
    assert rule["notify_on_drop"] is False
    assert rule["message_format"] == "slack_mrkdwn"
    assert rule["message_template"] == "*Matched:* ${matched_count}\n${items_text}"
    assert rule["items_template"] == "*${scope_name}* ${actual_count}/${expected_count}"
    assert rule["filters"] == [
        {
            "field": "event_type",
            "operator": "not_in",
            "values": [event_type_id],
            "id": rule["filters"][0]["id"],
        },
        {
            "field": "event",
            "operator": "not_in",
            "values": [event_id],
            "id": rule["filters"][1]["id"],
        },
    ]

    list_resp = await client.get("/api/v1/projects/alerting-project/alert-destinations")
    assert list_resp.status_code == 200
    listed = list_resp.json()
    assert len(listed) == 1
    assert listed[0]["rules"][0]["id"] == rule["id"]
    assert listed[0]["rules"][0]["confirm_hourly_anomalies"] is True

    update_resp = await client.patch(
        f"/api/v1/projects/alerting-project/alert-destinations/{destination_id}",
        json={"enabled": False},
    )
    assert update_resp.status_code == 200
    assert update_resp.json()["enabled"] is False


@pytest.mark.asyncio
async def test_alerting_destination_validates_credentials(client: AsyncClient) -> None:
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Alert Validation", "slug": "alert-validation", "description": ""},
    )
    assert project_resp.status_code == 201

    telegram_resp = await client.post(
        "/api/v1/projects/alert-validation/alert-destinations",
        json={
            "type": "telegram",
            "name": "Ops Bot",
            "enabled": True,
            "bot_token": "123456:abc def",
            "chat_id": "-100123",
        },
    )
    assert telegram_resp.status_code == 422
    assert "bot_token" in telegram_resp.text

    slack_resp = await client.post(
        "/api/v1/projects/alert-validation/alert-destinations",
        json={
            "type": "slack",
            "name": "Main Slack",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T000/B000/XXX",
        },
    )
    assert slack_resp.status_code == 201
    destination_id = slack_resp.json()["id"]

    update_resp = await client.patch(
        f"/api/v1/projects/alert-validation/alert-destinations/{destination_id}",
        json={"webhook_url": "https://hooks.slack.com/services/T000 /B000/XXX"},
    )
    assert update_resp.status_code == 422
    assert "webhook_url" in update_resp.text


@pytest.mark.asyncio
async def test_alerting_webhook_destination_crud_and_validation(client: AsyncClient) -> None:
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Webhook Alerts", "slug": "webhook-alerts", "description": ""},
    )
    assert project_resp.status_code == 201

    # Non-https target rejected.
    bad_url_resp = await client.post(
        "/api/v1/projects/webhook-alerts/alert-destinations",
        json={"type": "webhook", "name": "Bad", "target_url": "http://example.com/hook"},
    )
    assert bad_url_resp.status_code == 422
    assert "target_url" in bad_url_resp.text

    # A secret header requires both name and value.
    pair_resp = await client.post(
        "/api/v1/projects/webhook-alerts/alert-destinations",
        json={
            "type": "webhook",
            "name": "Pair",
            "target_url": "https://example.com/hook",
            "webhook_header_name": "Authorization",
        },
    )
    assert pair_resp.status_code == 422

    create_resp = await client.post(
        "/api/v1/projects/webhook-alerts/alert-destinations",
        json={
            "type": "webhook",
            "name": "Ops Webhook",
            "target_url": "https://example.com/hook",
            "webhook_header_name": "Authorization",
            "webhook_header_value": "Bearer secret",
        },
    )
    assert create_resp.status_code == 201
    destination = create_resp.json()
    assert destination["type"] == "webhook"
    assert destination["target_url_set"] is True
    assert destination["webhook_header_name"] == "Authorization"
    # Secrets are never echoed back.
    assert "target_url" not in destination
    assert "webhook_header_value" not in destination
    destination_id = destination["id"]

    bad_update = await client.patch(
        f"/api/v1/projects/webhook-alerts/alert-destinations/{destination_id}",
        json={"target_url": "ftp://example.com/hook"},
    )
    assert bad_update.status_code == 422
    assert "target_url" in bad_update.text

    good_update = await client.patch(
        f"/api/v1/projects/webhook-alerts/alert-destinations/{destination_id}",
        json={"target_url": "https://example.com/hook2", "name": "Renamed"},
    )
    assert good_update.status_code == 200
    assert good_update.json()["name"] == "Renamed"
    assert good_update.json()["target_url_set"] is True


@pytest.mark.asyncio
async def test_alerting_email_destination_crud_and_validation(client: AsyncClient) -> None:
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Email Alerts", "slug": "email-alerts", "description": ""},
    )
    assert project_resp.status_code == 201

    # Empty / malformed recipient list rejected.
    empty_resp = await client.post(
        "/api/v1/projects/email-alerts/alert-destinations",
        json={"type": "email", "name": "Bad", "email_recipients": "   ,  "},
    )
    assert empty_resp.status_code == 422

    bad_addr_resp = await client.post(
        "/api/v1/projects/email-alerts/alert-destinations",
        json={"type": "email", "name": "Bad", "email_recipients": "not-an-email"},
    )
    assert bad_addr_resp.status_code == 422

    # Newline in subject template is header injection → reject.
    bad_subject_resp = await client.post(
        "/api/v1/projects/email-alerts/alert-destinations",
        json={
            "type": "email",
            "name": "Bad Subject",
            "email_recipients": "alice@example.com",
            "email_subject_template": "spike\nBcc: attacker@example.com",
        },
    )
    assert bad_subject_resp.status_code == 422

    create_resp = await client.post(
        "/api/v1/projects/email-alerts/alert-destinations",
        json={
            "type": "email",
            "name": "Ops Email",
            "email_recipients": "alice@example.com, bob@example.com , alice@example.com",
            "email_from_address": "alerts@tripl-app.io",
            "email_subject_template": "[{project_name}] {rule_name}",
        },
    )
    assert create_resp.status_code == 201
    destination = create_resp.json()
    assert destination["type"] == "email"
    # Dedup + normalized whitespace in the recipient CSV.
    assert destination["email_recipients"] == "alice@example.com, bob@example.com"
    assert destination["email_from_address"] == "alerts@tripl-app.io"
    assert destination["email_subject_template"] == "[{project_name}] {rule_name}"
    destination_id = destination["id"]

    # Update validation: bad address in the new list is rejected; good update sticks.
    bad_update = await client.patch(
        f"/api/v1/projects/email-alerts/alert-destinations/{destination_id}",
        json={"email_recipients": "not-an-email"},
    )
    assert bad_update.status_code == 422

    good_update = await client.patch(
        f"/api/v1/projects/email-alerts/alert-destinations/{destination_id}",
        json={"email_recipients": "carol@example.com", "name": "Renamed Email"},
    )
    assert good_update.status_code == 200
    body = good_update.json()
    assert body["name"] == "Renamed Email"
    assert body["email_recipients"] == "carol@example.com"


@pytest.mark.asyncio
async def test_alerting_jira_destination_crud_and_validation(client: AsyncClient) -> None:
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Jira Alerts", "slug": "jira-alerts", "description": ""},
    )
    assert project_resp.status_code == 201

    # Non-https base_url rejected.
    bad_url_resp = await client.post(
        "/api/v1/projects/jira-alerts/alert-destinations",
        json={
            "type": "jira",
            "name": "Bad",
            "jira_base_url": "http://example.atlassian.net",
            "jira_auth_email": "alice@example.com",
            "jira_api_token": "secret",
            "jira_project_key": "ENG",
        },
    )
    assert bad_url_resp.status_code == 422

    # Lowercase / invalid project key rejected.
    bad_key_resp = await client.post(
        "/api/v1/projects/jira-alerts/alert-destinations",
        json={
            "type": "jira",
            "name": "Bad",
            "jira_base_url": "https://example.atlassian.net",
            "jira_auth_email": "alice@example.com",
            "jira_api_token": "secret",
            "jira_project_key": "engineering team",
        },
    )
    assert bad_key_resp.status_code == 422

    create_resp = await client.post(
        "/api/v1/projects/jira-alerts/alert-destinations",
        json={
            "type": "jira",
            "name": "Ops Jira",
            "jira_base_url": "https://example.atlassian.net/",
            "jira_auth_email": "alice@example.com",
            "jira_api_token": "secret-token",
            "jira_project_key": "eng",
            "jira_issue_type": "Bug",
        },
    )
    assert create_resp.status_code == 201
    destination = create_resp.json()
    assert destination["type"] == "jira"
    # base_url has trailing slash stripped, project key uppercased.
    assert destination["jira_base_url"] == "https://example.atlassian.net"
    assert destination["jira_project_key"] == "ENG"
    assert destination["jira_issue_type"] == "Bug"
    assert destination["jira_api_token_set"] is True
    # Secrets are never echoed back.
    assert "jira_api_token" not in destination
    destination_id = destination["id"]

    update_resp = await client.patch(
        f"/api/v1/projects/jira-alerts/alert-destinations/{destination_id}",
        json={"jira_issue_type": "Task", "name": "Renamed Jira"},
    )
    assert update_resp.status_code == 200
    body = update_resp.json()
    assert body["name"] == "Renamed Jira"
    assert body["jira_issue_type"] == "Task"


@pytest.mark.asyncio
async def test_alerting_linear_destination_crud_and_validation(client: AsyncClient) -> None:
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Linear Alerts", "slug": "linear-alerts", "description": ""},
    )
    assert project_resp.status_code == 201

    # Team id with whitespace rejected.
    bad_team_resp = await client.post(
        "/api/v1/projects/linear-alerts/alert-destinations",
        json={
            "type": "linear",
            "name": "Bad",
            "linear_api_key": "lin_api_xyz",
            "linear_team_id": "team with space",
        },
    )
    assert bad_team_resp.status_code == 422

    create_resp = await client.post(
        "/api/v1/projects/linear-alerts/alert-destinations",
        json={
            "type": "linear",
            "name": "Ops Linear",
            "linear_api_key": "lin_api_xyz",
            "linear_team_id": "team-eng-1",
            "linear_state_id": "state-backlog",
            "linear_label_ids": "label-1, label-2, label-1, ",
        },
    )
    assert create_resp.status_code == 201
    destination = create_resp.json()
    assert destination["type"] == "linear"
    assert destination["linear_team_id"] == "team-eng-1"
    assert destination["linear_state_id"] == "state-backlog"
    # Dedup + normalize: "label-1,label-2".
    assert destination["linear_label_ids"] == "label-1,label-2"
    assert destination["linear_api_key_set"] is True
    assert "linear_api_key" not in destination
    destination_id = destination["id"]

    update_resp = await client.patch(
        f"/api/v1/projects/linear-alerts/alert-destinations/{destination_id}",
        json={"linear_label_ids": None, "name": "Renamed Linear"},
    )
    assert update_resp.status_code == 200
    body = update_resp.json()
    assert body["name"] == "Renamed Linear"
    assert body["linear_label_ids"] is None


@pytest.mark.parametrize(
    "url",
    [
        "https://169.254.169.254/latest/meta-data/",  # cloud metadata
        "https://127.0.0.1/hook",  # loopback
        "https://10.0.0.5/hook",  # RFC1918
        "https://192.168.1.10/hook",  # RFC1918
        "https://172.16.0.1/hook",  # RFC1918
        "https://[::1]/hook",  # IPv6 loopback
    ],
)
def test_validate_webhook_target_url_rejects_internal_literal_ips(url: str) -> None:
    from tripl.alerting_validation import validate_webhook_target_url

    with pytest.raises(ValueError, match="private or internal"):
        validate_webhook_target_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://169.254.169.254/rest/api/3",
        "https://127.0.0.1",
        "https://10.0.0.5",
        "https://[::1]",
    ],
)
def test_validate_jira_base_url_rejects_internal_literal_ips(url: str) -> None:
    from tripl.alerting_validation import validate_jira_base_url

    with pytest.raises(ValueError, match="private or internal"):
        validate_jira_base_url(url)


def test_validate_webhook_target_url_rejects_hostname_resolving_to_private(monkeypatch) -> None:
    import tripl.alerting_validation as av

    def fake_getaddrinfo(host, *args, **kwargs):
        # Simulate an attacker-controlled DNS name pointing at the metadata IP.
        return [(2, 1, 6, "", ("169.254.169.254", 0))]

    monkeypatch.setattr(av.socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ValueError, match="private or internal"):
        av.validate_webhook_target_url("https://evil.example.com/hook")


def test_validate_webhook_target_url_fails_closed_on_dns_error(monkeypatch) -> None:
    import socket as socket_module

    import tripl.alerting_validation as av

    def fake_getaddrinfo(host, *args, **kwargs):
        raise socket_module.gaierror("name does not resolve")

    monkeypatch.setattr(av.socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ValueError, match="could not be resolved"):
        av.validate_webhook_target_url("https://nope.invalid/hook")


def test_validate_webhook_target_url_allows_public_host(monkeypatch) -> None:
    import tripl.alerting_validation as av

    def fake_getaddrinfo(host, *args, **kwargs):
        return [(2, 1, 6, "", ("93.184.216.34", 0))]  # example.com (public)

    monkeypatch.setattr(av.socket, "getaddrinfo", fake_getaddrinfo)
    assert (
        av.validate_webhook_target_url("https://hooks.example.com/abc")
        == "https://hooks.example.com/abc"
    )


@pytest.mark.asyncio
async def test_destination_test_send_reaches_the_channel_and_logs_no_delivery(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """'webhook set' says a value is STORED, not that it arrives."""
    from tripl.models.audit_log import AuditLog
    from tripl.worker.tasks import alerts

    posted: list[tuple[str, dict[str, object]]] = []

    def capture_post_json(
        url: str,
        body: dict[str, object],
        headers: dict[str, str] | None = None,
    ) -> dict[str, object] | None:
        posted.append((url, body))
        return None

    monkeypatch.setattr(alerts, "_post_json", capture_post_json)
    await client.post(
        "/api/v1/projects",
        json={"name": "Test Send", "slug": "test-send", "description": ""},
    )
    destination_id, _rule_id = await _seed_slack_destination_with_rule(client, "test-send")

    resp = await client.post(f"/api/v1/projects/test-send/alert-destinations/{destination_id}/test")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["error"] is None
    assert body["sent_at"] is not None

    assert len(posted) == 1
    url, payload = posted[0]
    assert "hooks.slack.com" in url
    text = payload["text"]
    assert isinstance(text, str)
    # Unmistakably a test to whoever reads the channel: nobody in that channel
    # asked for this message.
    assert "tripl test message" in text
    assert "No alert fired" in text

    async with TestSessionLocal() as session:
        # NOT in the Delivery log: a test row would have to borrow a real rule and
        # a real scan (both FKs are NOT NULL) and claim they fired.
        deliveries = (await session.execute(select(AlertDelivery))).scalars().all()
        assert deliveries == []
        # The operator action is recorded where operator actions belong.
        actions = [
            row.action
            for row in (await session.execute(select(AuditLog))).scalars().all()
            if row.action == "alert_destination.test"
        ]
        assert actions == ["alert_destination.test"]


@pytest.mark.asyncio
async def test_destination_test_send_reports_a_channel_refusal_as_an_answer(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A revoked token is the thing the probe exists to find, so it comes back as
    ok=false with the channel's own words — not as a 500 reading "Tripl broke"."""
    from tripl.worker.tasks import alerts

    def refuse(
        url: str,
        body: dict[str, object],
        headers: dict[str, str] | None = None,
    ) -> dict[str, object] | None:
        raise ValueError("HTTP 401 from https://hooks.slack.com: invalid_token")

    monkeypatch.setattr(alerts, "_post_json", refuse)
    await client.post(
        "/api/v1/projects",
        json={"name": "Test Refused", "slug": "test-refused", "description": ""},
    )
    destination_id, _rule_id = await _seed_slack_destination_with_rule(client, "test-refused")

    resp = await client.post(
        f"/api/v1/projects/test-refused/alert-destinations/{destination_id}/test"
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert "401" in body["error"]
    assert "invalid_token" in body["error"]
    assert body["sent_at"] is None


@pytest.mark.asyncio
async def test_destination_test_send_on_a_demo_project_never_leaves_the_box(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A demo is zero-egress: its local sink tests ok with no
    network, and its disabled Slack example is refused rather than sent."""
    from tripl.worker.tasks import alerts

    def explode(
        url: str,
        body: dict[str, object],
        headers: dict[str, str] | None = None,
    ) -> dict[str, object] | None:
        raise AssertionError("a demo project must make no outbound request")

    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Demo Test Send", "slug": "demo-test-send", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    # Created while the project is still real: a demo may not gain an external
    # destination through the API, which is exactly the row a demo ships.
    slack_id, _rule_id = await _seed_slack_destination_with_rule(client, "demo-test-send")
    async with TestSessionLocal() as session:
        project = await session.get(Project, project_id)
        assert project is not None
        project.is_demo = True
        await session.commit()

    sink_resp = await client.post(
        "/api/v1/projects/demo-test-send/alert-destinations",
        json={"type": "demo_sink", "name": "Local sink", "enabled": True},
    )
    assert sink_resp.status_code == 201
    sink_id = sink_resp.json()["id"]

    monkeypatch.setattr(alerts, "_post_json", explode)

    sink_test = await client.post(
        f"/api/v1/projects/demo-test-send/alert-destinations/{sink_id}/test"
    )
    assert sink_test.status_code == 200
    assert sink_test.json()["ok"] is True
    assert sink_test.json()["sent_at"] is not None

    slack_test = await client.post(
        f"/api/v1/projects/demo-test-send/alert-destinations/{slack_id}/test"
    )
    assert slack_test.status_code == 200
    assert slack_test.json()["ok"] is False
    assert "Demo projects cannot send external alerts" in slack_test.json()["error"]


def test_monitor_and_test_send_contracts_declare_every_field_they_always_send() -> None:
    """A default on a response model is not a behaviour, it is a claim to the
    generated client that the key may be missing.

    ``muted``/``muted_until``/``last_delivery_at``/``last_delivery_status``
    described the same AlertRule on both payload families and disagreed about
    whether they were optional, so one object had two TypeScript shapes.
    """
    from tripl.main import app

    schemas = app.openapi()["components"]["schemas"]

    shared_rule_fields = {"muted", "muted_until", "last_delivery_at", "last_delivery_status"}
    assert shared_rule_fields <= set(schemas["AlertRuleResponse"]["required"])
    assert shared_rule_fields <= set(schemas["MonitorDetailResponse"]["required"])
    assert {"muted", "muted_until"} <= set(schemas["MonitorSummaryItem"]["required"])
    # The two monitor timestamps have no rule counterpart but are sent just as
    # unconditionally, by the same two builders.
    assert {"last_anomaly_at", "last_notified_at"} <= set(schemas["MonitorSummaryItem"]["required"])
    # Same doctrine for the scan binding: nullable, always sent. A default would
    # let the generated client treat "every scan in the project" and "the server
    # did not say" as one value — and ``AlertRuleResponse`` already declares
    # ``scan_config_id`` required-but-nullable for the very same column, so a
    # default here would give one AlertRule two shapes again.
    assert "scan_config_id" in set(schemas["AlertRuleResponse"]["required"])
    assert {"scan_config_id", "scan_name"} <= set(schemas["MonitorDetailResponse"]["required"])
    # The test-send reply serializes both on every response, including the
    # ``None`` half of each pair — exactly the mismatch ``event_id`` warns about.
    assert {"ok", "error", "sent_at"} <= set(schemas["AlertDestinationTestResponse"]["required"])


@pytest.mark.asyncio
async def test_destination_card_reads_every_mute_against_the_clock_it_was_given(
    client: AsyncClient,
) -> None:
    """``destination_to_response`` used to read ``datetime.now`` itself, so the
    list built one clock PER DESTINATION while its comment promised one for the
    whole response."""
    from tripl.services._alerting_destinations import destination_to_response, get_destination
    from tripl.services._alerting_health import DestinationHealth

    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "One Clock", "slug": "one-clock"},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])

    destination_resp = await client.post(
        "/api/v1/projects/one-clock/alert-destinations",
        json={
            "type": "slack",
            "name": "Ops",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T1/B1/clock",
        },
    )
    assert destination_resp.status_code == 201
    destination_id = uuid.UUID(destination_resp.json()["id"])

    rule_resp = await client.post(
        f"/api/v1/projects/one-clock/alert-destinations/{destination_id}/rules",
        json={"name": "Rule", "enabled": True, "filters": []},
    )
    assert rule_resp.status_code == 201
    rule_id = rule_resp.json()["id"]

    muted_until = datetime.now(UTC) + timedelta(days=1)
    mute_resp = await client.post(
        f"/api/v1/projects/one-clock/monitors/{rule_id}/mute",
        json={"muted_until": muted_until.isoformat()},
    )
    assert mute_resp.status_code == 200

    async with TestSessionLocal() as session:
        destination = await get_destination(
            session,
            project_id=project_id,
            destination_id=destination_id,
        )
        during = destination_to_response(
            destination,
            DestinationHealth(),
            now=muted_until - timedelta(hours=1),
        )
        after = destination_to_response(
            destination,
            DestinationHealth(),
            now=muted_until + timedelta(hours=1),
        )

    # The second call asks about an instant a day in the future. A function
    # reading its own clock would answer "still muted" for both.
    assert during.rules[0].muted is True
    assert after.rules[0].muted is False
    assert after.rules[0].muted_until is not None


@pytest.mark.asyncio
async def test_naming_a_destination_for_the_audit_log_costs_no_rollup_queries(
    client: AsyncClient,
) -> None:
    """Delete and test-send both had to name the destination in the audit entry,
    and both did it by calling ``get_destination`` — which is
    ``get_destination_response``, i.e. the four delete-impact aggregates of
    ``load_destination_health`` plus a second load of the row."""
    from tripl.models.audit_log import AuditLog

    # Shared with test_project_lookup_perf rather than copied: there is one right
    # way to count what the test engine executed.
    from tripl.tests._sql_capture import captured_sql
    from tripl.worker.tasks import alerts

    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Cheap Name", "slug": "cheap-name"},
    )
    assert project_resp.status_code == 201

    async def _make_destination(name: str) -> str:
        resp = await client.post(
            "/api/v1/projects/cheap-name/alert-destinations",
            json={
                "type": "slack",
                "name": name,
                "enabled": True,
                "webhook_url": "https://hooks.slack.com/services/T1/B1/cheap",
            },
        )
        assert resp.status_code == 201
        return str(resp.json()["id"])

    def _aggregate_statements(statements: list[str]) -> list[str]:
        return [statement for statement in statements if "count(" in statement.lower()]

    sent: list[str] = []

    def _fake_slack(webhook_url: str, message: str, **_kwargs: object) -> None:
        sent.append(message)

    monkeypatched = alerts._send_slack_message
    alerts._send_slack_message = _fake_slack  # type: ignore[assignment]
    try:
        test_target = await _make_destination("Test Me")
        with captured_sql() as statements:
            test_resp = await client.post(
                f"/api/v1/projects/cheap-name/alert-destinations/{test_target}/test"
            )
        assert test_resp.status_code == 200
        assert test_resp.json()["ok"] is True
        assert sent
        assert _aggregate_statements(statements) == []
    finally:
        alerts._send_slack_message = monkeypatched  # type: ignore[assignment]

    delete_target = await _make_destination("Delete Me")
    with captured_sql() as statements:
        delete_resp = await client.delete(
            f"/api/v1/projects/cheap-name/alert-destinations/{delete_target}"
        )
    assert delete_resp.status_code == 204
    assert _aggregate_statements(statements) == []

    # Both entries still NAME the destination the operator acted on, which is the
    # only reason the extra load existed.
    async with TestSessionLocal() as session:
        rows = (
            (
                await session.execute(
                    select(AuditLog.action, AuditLog.target_name).where(
                        AuditLog.target_type == "alert_destination"
                    )
                )
            )
            .tuples()
            .all()
        )
    named = {action: target_name for action, target_name in rows}
    assert named["alert_destination.test"] == "Test Me"
    assert named["alert_destination.delete"] == "Delete Me"
