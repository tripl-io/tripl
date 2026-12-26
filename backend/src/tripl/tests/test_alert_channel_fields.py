"""One table names every channel field, and every reader of a destination follows it."""

from __future__ import annotations

from dataclasses import fields

import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import inspect, select

from tripl.alert_channel_fields import CHANNEL_FIELD_BY_NAME, CHANNEL_FIELDS, ChannelField
from tripl.crypto import decrypt_value, encrypt_value
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.alert_rule import AlertRule
from tripl.outbound.plain import ChannelTarget
from tripl.schemas.alerting import (
    AlertDestinationCreate,
    AlertDestinationDraftTestRequest,
    AlertDestinationResponse,
    AlertDestinationUpdate,
    AlertRuleCreate,
    AlertRuleResponse,
    MonitorDetailResponse,
)
from tripl.services.alerting.alerting_test_send import _build_draft_target
from tripl.tests.conftest import TestSessionLocal

# A legal value for every field, already in the form the row stores.
VALUES = {
    "webhook_url": "https://hooks.slack.com/services/T0/B0/x",
    "bot_token": "123:abc",
    "chat_id": "-100",
    "target_url": "https://hooks.example.com/in",
    "webhook_header_name": "X-Token",
    "webhook_header_value": "Bearer t",
    "email_recipients": "ops@example.com",
    "email_from_address": "Ops <ops@example.com>",
    "email_subject_template": "Alert",
    "jira_base_url": "https://acme.atlassian.net",
    "jira_auth_email": "bot@example.com",
    "jira_api_token": "token",
    "jira_project_key": "ENG",
    "jira_issue_type": "Bug",
    "linear_api_key": "key",
    "linear_team_id": "team",
    "linear_state_id": "state",
    "linear_label_ids": "l1,l2",
    "pagerduty_routing_key": "R0uT1nG",
    "pagerduty_severity": "critical",
    "teams_webhook_url": "https://acme.webhook.office.com/x",
}
REAL_CHANNELS = [channel for channel, channel_fields in CHANNEL_FIELDS.items() if channel_fields]


@pytest.fixture(autouse=True)
def _hosts_are_public(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tripl.outbound.http.reject_private_target", lambda _url, *, field: None)


def _stored(row: AlertDestination, field: ChannelField) -> str | None:
    value = getattr(row, field.column)
    return decrypt_value(value) if field.secret and value is not None else value


async def _row(client: AsyncClient, channel: str) -> tuple[str, str]:
    """A project with one ``channel`` destination: its collection URL and its id."""
    slug = f"fields-{channel}"
    created = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert created.status_code == 201, created.text
    url = f"/api/v1/projects/{slug}/alert-destinations"
    # Every channel's fields are sent: only this channel's may be stored.
    response = await client.post(url, json={"type": channel, "name": "Ops", **VALUES})
    assert response.status_code == 201, response.text
    return url, response.json()["id"]


async def _load() -> AlertDestination:
    async with TestSessionLocal() as session:
        return (await session.execute(select(AlertDestination))).scalar_one()


def test_the_table_covers_every_destination_type_column_and_schema() -> None:
    names = set(CHANNEL_FIELD_BY_NAME)
    assert set(CHANNEL_FIELDS) == set(AlertDestinationType)
    assert names == set(VALUES)

    own_columns = {
        *("id", "project_id", "type", "name", "enabled", "created_at", "updated_at"),
        *("weekly_digest_enabled", "plan_changes_enabled", "simulate_first_attempt_failure"),
        *("delivery_schedule_cron", "last_flushed_at"),
    }
    assert {field.column for field in CHANNEL_FIELD_BY_NAME.values()} == (
        set(inspect(AlertDestination).columns.keys()) - own_columns
    )

    assert names <= set(AlertDestinationCreate.model_fields)
    assert names <= set(AlertDestinationUpdate.model_fields)
    # A test message has no subject template.
    sent = names - {"email_subject_template"}
    assert sent <= set(AlertDestinationDraftTestRequest.model_fields)
    assert sent <= {item.name for item in fields(ChannelTarget)}
    plain = {field.name for field in CHANNEL_FIELD_BY_NAME.values() if not field.secret}
    assert names & set(AlertDestinationResponse.model_fields) == plain


@pytest.mark.parametrize("name", list(CHANNEL_FIELD_BY_NAME))
def test_no_field_can_be_given_to_a_demo_sink(name: str) -> None:
    with pytest.raises(ValidationError, match="demo_sink destination is a local sink"):
        AlertDestinationCreate.model_validate(
            {"type": "demo_sink", "name": "Sink", name: VALUES[name]}
        )


@pytest.mark.parametrize("name", list(CHANNEL_FIELD_BY_NAME))
def test_a_patch_refuses_what_a_create_refuses(name: str) -> None:
    channel = next(
        channel for channel, own in CHANNEL_FIELDS.items() if name in {field.name for field in own}
    )
    bad = "\x01 bad \n value"

    with pytest.raises(ValidationError) as on_update:
        AlertDestinationUpdate.model_validate({name: bad})
    with pytest.raises(ValidationError) as on_create:
        AlertDestinationCreate.model_validate({"type": channel, "name": "Ops", **VALUES, name: bad})

    assert on_update.value.errors()[0]["msg"] == on_create.value.errors()[0]["msg"]


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", REAL_CHANNELS)
async def test_create_stores_the_fields_of_its_own_channel_only(
    client: AsyncClient, channel: str
) -> None:
    await _row(client, channel)
    row = await _load()

    own = {field.name for field in CHANNEL_FIELDS[channel]}
    for field in CHANNEL_FIELD_BY_NAME.values():
        assert _stored(row, field) == (VALUES[field.name] if field.name in own else None), field


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", REAL_CHANNELS)
async def test_a_null_in_a_patch_keeps_clears_or_is_refused(
    client: AsyncClient, channel: str
) -> None:
    url, destination_id = await _row(client, channel)
    clears = {
        "email_from_address": None,
        "email_subject_template": None,
        "linear_state_id": None,
        "linear_label_ids": None,
        "pagerduty_severity": "error",
        "webhook_header_name": None,
    }

    for field in CHANNEL_FIELD_BY_NAME.values():
        before = await _load()
        response = await client.patch(f"{url}/{destination_id}", json={field.name: None})
        after = await _load()

        if channel == "telegram" and field.name == "chat_id":
            assert response.status_code == 422, response.text
            assert "chat_id cannot be cleared" in response.json()["detail"]
        else:
            assert response.status_code == 200, response.text
        for other in CHANNEL_FIELD_BY_NAME.values():
            expected = _stored(before, other)
            if other == field and field in CHANNEL_FIELDS[channel]:
                expected = clears.get(field.name, expected)
            if field.name == "webhook_header_name" and other.name == "webhook_header_value":
                # The header is a pair: removing the name removes its secret.
                expected = None
            assert _stored(after, other) == expected, (field.name, other.name)


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", REAL_CHANNELS)
async def test_a_patch_writes_the_fields_of_its_own_channel_only(
    client: AsyncClient, channel: str
) -> None:
    url, destination_id = await _row(client, channel)
    changed = {
        "webhook_url": "https://hooks.slack.com/services/T0/B0/y",
        "bot_token": "456:def",
        "chat_id": "@ops",
        "target_url": "https://hooks.example.com/other",
        "webhook_header_name": "X-Other",
        "webhook_header_value": "Bearer u",
        "email_recipients": "dev@example.com",
        "email_from_address": "dev@example.com",
        "email_subject_template": "Changed",
        "jira_base_url": "https://other.atlassian.net",
        "jira_auth_email": "dev@example.com",
        "jira_api_token": "token2",
        "jira_project_key": "OPS",
        "jira_issue_type": "Task",
        "linear_api_key": "key2",
        "linear_team_id": "team2",
        "linear_state_id": "state2",
        "linear_label_ids": "l3",
        "pagerduty_routing_key": "R0uT1nG2",
        "pagerduty_severity": "info",
        "teams_webhook_url": "https://acme.webhook.office.com/y",
    }
    assert set(changed) == set(CHANNEL_FIELD_BY_NAME)

    response = await client.patch(f"{url}/{destination_id}", json=changed)
    assert response.status_code == 200, response.text

    row = await _load()
    own = {field.name for field in CHANNEL_FIELDS[channel]}
    for field in CHANNEL_FIELD_BY_NAME.values():
        assert _stored(row, field) == (changed[field.name] if field.name in own else None), field
        if not field.secret:
            assert response.json()[field.name] == getattr(row, field.name)


def _full_row(channel: str) -> AlertDestination:
    return AlertDestination(
        type=channel,
        name="Ops",
        **{
            field.column: encrypt_value(VALUES[field.name]) if field.secret else VALUES[field.name]
            for field in CHANNEL_FIELD_BY_NAME.values()
        },
    )


def test_a_stored_destination_sends_every_setting_it_holds() -> None:
    target = ChannelTarget.from_destination(_full_row("slack"))

    assert (target.destination_type, target.destination_name) == ("slack", "Ops")
    for name in set(CHANNEL_FIELD_BY_NAME) - {"email_subject_template"}:
        assert getattr(target, name) == VALUES[name], name


def test_a_draft_borrows_the_stored_secrets_and_nothing_else() -> None:
    row = _full_row("slack")
    named = AlertDestinationDraftTestRequest(type="slack", webhook_header_name="X-Token")

    borrowed = _build_draft_target(named, row, destination_name="Ops")
    alone = _build_draft_target(named, None, destination_name="Ops")
    headerless = _build_draft_target(
        AlertDestinationDraftTestRequest(type="slack"), row, destination_name="Ops"
    )

    for field in CHANNEL_FIELD_BY_NAME.values():
        if field.name in {"email_subject_template", "webhook_header_name"}:
            continue
        assert getattr(alone, field.name) is None, field
        assert getattr(borrowed, field.name) == (VALUES[field.name] if field.secret else None), (
            field
        )
    assert headerless.webhook_header_value is None


@pytest.mark.asyncio
async def test_every_rule_setting_survives_create_and_both_readings(client: AsyncClient) -> None:
    """Each flag and threshold is stored as sent and read back by the card and the monitor."""
    url, destination_id = await _row(client, "slack")
    defaults = AlertRuleCreate(name="Rule").model_dump(mode="json")
    body = {
        **{name: not value for name, value in defaults.items() if isinstance(value, bool)},
        "notify_on_drop": True,
        "name": "Rule",
        "min_percent_delta": 11.0,
        "min_absolute_delta": 12.0,
        "min_expected_count": 13.0,
        "cooldown_minutes": 14,
        "message_template": "Fired",
        "items_template": "- ${scope_name}",
    }

    created = await client.post(f"{url}/{destination_id}/rules", json=body)
    assert created.status_code == 201, created.text
    async with TestSessionLocal() as session:
        rule = (await session.execute(select(AlertRule))).scalar_one()
    monitor = await client.get(f"/api/v1/projects/fields-slack/monitors/{created.json()['id']}")
    assert monitor.status_code == 200, monitor.text

    for name, value in body.items():
        assert getattr(rule, name) == value, name
        assert name in AlertRuleResponse.model_fields
        assert created.json()[name] == value, name
        if name in MonitorDetailResponse.model_fields and name != "enabled":
            assert monitor.json()[name] == value, name
    assert monitor.json()["enabled"] is False
    assert monitor.json()["rule_enabled"] is False
    assert monitor.json()["destination_enabled"] is True
