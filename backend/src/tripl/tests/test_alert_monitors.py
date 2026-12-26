"""Monitors and rules: mutes, what a delete would destroy, and the delivery total."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient

from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.scan_config import ScanConfig
from tripl.tests._alert_world import (
    _inbox_item,
    _seed_inbox_delivery,
    _seed_inbox_fixture,
    _seed_slack_destination_with_rule,
)
from tripl.tests.conftest import TestSessionLocal


@pytest.mark.asyncio
async def test_monitor_detail_mute_and_unmute(client: AsyncClient) -> None:
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Monitor Detail", "slug": "monitor-detail", "description": ""},
    )
    assert project_resp.status_code == 201

    destination_resp = await client.post(
        "/api/v1/projects/monitor-detail/alert-destinations",
        json={
            "type": "slack",
            "name": "Mon Slack",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T1/B1/mon",
        },
    )
    assert destination_resp.status_code == 201
    destination_id = destination_resp.json()["id"]

    rule_resp = await client.post(
        f"/api/v1/projects/monitor-detail/alert-destinations/{destination_id}/rules",
        json={"name": "Mon Rule", "enabled": True, "filters": []},
    )
    assert rule_resp.status_code == 201
    rule_id = rule_resp.json()["id"]

    detail_resp = await client.get(f"/api/v1/projects/monitor-detail/monitors/{rule_id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["rule_id"] == rule_id
    assert detail["status"] == "healthy"
    assert detail["muted"] is False
    assert detail["muted_until"] is None
    assert detail["rule_enabled"] is True
    assert detail["destination_enabled"] is True
    assert detail["total_deliveries"] == 0
    assert detail["last_delivery_at"] is None
    # The project-wide default, which is what every rule is created with and
    # every rule predating the column carries. The scan join is an OUTER one for
    # exactly this row; an inner join would 404 here.
    assert detail["scan_config_id"] is None
    assert detail["scan_name"] is None

    # A mute in the past is rejected.
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    bad_mute = await client.post(
        f"/api/v1/projects/monitor-detail/monitors/{rule_id}/mute",
        json={"muted_until": past},
    )
    assert bad_mute.status_code == 422

    muted_until = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    mute_resp = await client.post(
        f"/api/v1/projects/monitor-detail/monitors/{rule_id}/mute",
        json={"muted_until": muted_until},
    )
    assert mute_resp.status_code == 200
    assert mute_resp.json()["muted"] is True
    assert mute_resp.json()["muted_until"] is not None
    # All three endpoints return MonitorDetailResponse through one builder, and
    # all three had to be rewired for the scan join — a GET-only assertion would
    # miss a POST that stopped compiling the pair.
    assert mute_resp.json()["scan_config_id"] is None
    assert mute_resp.json()["scan_name"] is None

    # The summary list reflects the mute too.
    summary_resp = await client.get("/api/v1/projects/monitor-detail/monitors-summary")
    assert summary_resp.status_code == 200
    summary_monitor = next(
        monitor for monitor in summary_resp.json()["monitors"] if monitor["rule_id"] == rule_id
    )
    assert summary_monitor["muted"] is True

    unmute_resp = await client.post(f"/api/v1/projects/monitor-detail/monitors/{rule_id}/unmute")
    assert unmute_resp.status_code == 200
    assert unmute_resp.json()["muted"] is False
    assert unmute_resp.json()["muted_until"] is None
    assert unmute_resp.json()["scan_config_id"] is None
    assert unmute_resp.json()["scan_name"] is None

    missing_resp = await client.get(f"/api/v1/projects/monitor-detail/monitors/{uuid.uuid4()}")
    assert missing_resp.status_code == 404


@pytest.mark.asyncio
async def test_rule_carries_the_same_mute_state_as_its_monitor(client: AsyncClient) -> None:
    """The destination card and the monitors screen render the SAME AlertRule and
    used to disagree about its mute, because AlertRuleResponse had no mute state
    at all — so the card could neither show nor set one."""
    await client.post(
        "/api/v1/projects",
        json={"name": "Rule Mute", "slug": "rule-mute", "description": ""},
    )
    destination_id, rule_id = await _seed_slack_destination_with_rule(client, "rule-mute")

    async def read_rule() -> dict[str, object]:
        resp = await client.get("/api/v1/projects/rule-mute/alert-destinations")
        assert resp.status_code == 200
        return resp.json()[0]["rules"][0]

    rule = await read_rule()
    assert rule["muted"] is False
    assert rule["muted_until"] is None

    muted_until = datetime.now(UTC) + timedelta(hours=2)
    mute_resp = await client.post(
        f"/api/v1/projects/rule-mute/monitors/{rule_id}/mute",
        json={"muted_until": muted_until.isoformat()},
    )
    assert mute_resp.status_code == 200
    assert mute_resp.json()["muted"] is True

    rule = await read_rule()
    monitor = (await client.get(f"/api/v1/projects/rule-mute/monitors/{rule_id}")).json()
    assert rule["muted"] is True
    assert rule["muted"] == monitor["muted"]
    assert rule["muted_until"] == monitor["muted_until"]

    # A mute that has run out. It can only arrive by the passage of time — the
    # mute route refuses a past instant — so it is written straight to the row.
    async with TestSessionLocal() as session:
        db_rule = await session.get(AlertRule, uuid.UUID(rule_id))
        assert db_rule is not None
        db_rule.muted_until = datetime.now(UTC) - timedelta(hours=1)
        await session.commit()

    rule = await read_rule()
    monitor = (await client.get(f"/api/v1/projects/rule-mute/monitors/{rule_id}")).json()
    assert rule["muted"] is False
    assert monitor["muted"] is False
    # The stored instant survives, so the card can still offer "unmute" on a rule
    # whose mute has lapsed; `muted` is the claim about NOW.
    assert rule["muted_until"] is not None


@pytest.mark.asyncio
async def test_rule_mute_still_requires_an_expiry(client: AsyncClient) -> None:
    """A null ``muted_until`` means the OPPOSITE thing on a rule, and must stay 422.

    An earlier fix made "null = muted forever" true on ``AlertCorrelationState``. On
    ``AlertRule`` null means NOT MUTED — ``is_rule_muted`` answers False for it,
    and null is the default on every rule ever created — so relaxing
    ``MonitorMuteRequest.muted_until`` to match the inbox payload would report
    every monitor in the fleet as muted at once, with no test objecting.

    This is cheap insurance directly proportional to the blast radius of the
    semantic split: one column name, one domain, two opposite readings. The
    rule's permanent lever is ``enabled``, not a null expiry.
    """
    await client.post(
        "/api/v1/projects",
        json={"name": "Rule Mute Guard", "slug": "rule-mute-guard", "description": ""},
    )
    _destination_id, rule_id = await _seed_slack_destination_with_rule(client, "rule-mute-guard")

    # Neither spelling of "no expiry" is a rule mute.
    omitted = await client.post(
        f"/api/v1/projects/rule-mute-guard/monitors/{rule_id}/mute",
        json={},
    )
    assert omitted.status_code == 422
    explicit_null = await client.post(
        f"/api/v1/projects/rule-mute-guard/monitors/{rule_id}/mute",
        json={"muted_until": None},
    )
    assert explicit_null.status_code == 422

    # ...and the rule it failed to mute still carries the null it was born with,
    # which every payload must keep reading as NOT muted.
    async with TestSessionLocal() as session:
        db_rule = await session.get(AlertRule, uuid.UUID(rule_id))
        assert db_rule is not None
        assert db_rule.muted_until is None

    monitor = (await client.get(f"/api/v1/projects/rule-mute-guard/monitors/{rule_id}")).json()
    assert monitor["muted"] is False
    assert monitor["muted_until"] is None

    destinations = (await client.get("/api/v1/projects/rule-mute-guard/alert-destinations")).json()
    assert destinations[0]["rules"][0]["muted"] is False

    summary = (await client.get("/api/v1/projects/rule-mute-guard/monitors-summary")).json()
    summary_monitor = next(item for item in summary["monitors"] if item["rule_id"] == rule_id)
    assert summary_monitor["muted"] is False


@pytest.mark.asyncio
async def test_delete_confirm_can_state_what_it_would_destroy(client: AsyncClient) -> None:
    """Both AlertDelivery FKs are ondelete=CASCADE and the Inbox INNER JOINs
    through them, so deleting a rule or a destination silently takes the delivery
    history and the incidents with it. The confirm needs numbers."""
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Delete Impact", "slug": "delete-impact", "description": ""},
    )
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(
        project_id, rule_names=("Rule A", "Rule B")
    )
    rule_a, rule_b = rule_ids
    shared_group = uuid.uuid4()
    only_a_group = uuid.uuid4()
    now = datetime.now(UTC)

    async def seed(rule_id: uuid.UUID, created_at: datetime, groups: list[uuid.UUID]) -> uuid.UUID:
        return await _seed_inbox_delivery(
            project_id,
            scan_config_id=scan_config_id,
            destination_id=destination_id,
            rule_id=rule_id,
            created_at=created_at,
            items=[
                _inbox_item(
                    scope_type="event",
                    bucket=created_at,
                    percent_delta=50.0,
                    correlation_group_id=group_id,
                )
                for group_id in groups
            ],
        )

    await seed(rule_a, now - timedelta(hours=3), [shared_group, only_a_group])
    newest_a = await seed(rule_a, now - timedelta(hours=1), [shared_group])
    await seed(rule_b, now - timedelta(hours=2), [shared_group])
    async with TestSessionLocal() as session:
        delivery = await session.get(AlertDelivery, newest_a)
        assert delivery is not None
        delivery.status = AlertDeliveryStatus.failed.value
        await session.commit()

    listed = (await client.get("/api/v1/projects/delete-impact/alert-destinations")).json()
    assert len(listed) == 1
    destination = listed[0]
    rules = {rule["id"]: rule for rule in destination["rules"]}

    # ``total_deliveries`` on a RULE, not ``delivery_count``: the monitor detail
    # already publishes this same all-time count under that name, and
    # ``delivery_count`` means the deliveries of one INCIDENT on the inbox group.
    assert rules[str(rule_a)]["total_deliveries"] == 2
    assert "delivery_count" not in rules[str(rule_a)]
    assert rules[str(rule_a)]["incident_count"] == 2
    assert rules[str(rule_b)]["total_deliveries"] == 1
    assert rules[str(rule_b)]["incident_count"] == 1

    # The DESTINATION keeps ``delivery_count``: it is a destination-wide total
    # with no monitor counterpart to disagree with.
    assert destination["delivery_count"] == 3
    # The point of querying the destination total separately: `shared_group` is
    # carried by BOTH rules, so summing the per-rule DISTINCT counts would claim
    # three incidents where there are two.
    assert destination["incident_count"] == 2

    # Delivery health of the newest delivery, per rule, not per destination.
    assert rules[str(rule_a)]["last_delivery_status"] == "failed"
    assert rules[str(rule_b)]["last_delivery_status"] == "sent"
    assert rules[str(rule_a)]["last_delivery_at"] > rules[str(rule_b)]["last_delivery_at"]

    # A rule that has never delivered says so rather than omitting the fields.
    fresh_resp = await client.post(
        f"/api/v1/projects/delete-impact/alert-destinations/{destination_id}/rules",
        json={"name": "Rule C", "enabled": True},
    )
    assert fresh_resp.status_code == 201
    fresh = fresh_resp.json()
    assert fresh["total_deliveries"] == 0
    assert fresh["incident_count"] == 0
    assert fresh["last_delivery_at"] is None
    assert fresh["last_delivery_status"] is None


@pytest.mark.asyncio
async def test_rule_and_monitor_report_one_delivery_total_under_one_name(
    client: AsyncClient,
) -> None:
    """A monitor IS an alert rule, so its all-time delivery count must not have
    two names — and ``delivery_count`` was already taken by the inbox group,
    where it means the deliveries of ONE incident."""
    from tripl.services.alerting.alerting_health import load_destination_health

    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "One Name", "slug": "one-name"},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])

    destination_resp = await client.post(
        "/api/v1/projects/one-name/alert-destinations",
        json={
            "type": "slack",
            "name": "Ops",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T1/B1/one",
        },
    )
    assert destination_resp.status_code == 201
    destination_id = destination_resp.json()["id"]

    rule_resp = await client.post(
        f"/api/v1/projects/one-name/alert-destinations/{destination_id}/rules",
        json={"name": "Rule", "enabled": True, "filters": []},
    )
    assert rule_resp.status_code == 201
    rule_id = rule_resp.json()["id"]

    now = datetime.now(UTC)
    async with TestSessionLocal() as session, session.begin():
        data_source = DataSource(
            id=uuid.uuid4(),
            name="ds",
            db_type="clickhouse",
            host="h",
            port=8123,
            database_name="d",
            username="u",
            password_encrypted="",
        )
        session.add(data_source)
        await session.flush()
        scan = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=data_source.id,
            project_id=project_id,
            name="sc",
            base_query="SELECT 1",
            cardinality_threshold=100,
            interval="1h",
        )
        session.add(scan)
        await session.flush()
        for index, status in enumerate((AlertDeliveryStatus.sent, AlertDeliveryStatus.failed)):
            session.add(
                AlertDelivery(
                    id=uuid.uuid4(),
                    project_id=project_id,
                    scan_config_id=scan.id,
                    destination_id=uuid.UUID(destination_id),
                    rule_id=uuid.UUID(rule_id),
                    status=status.value,
                    channel="slack",
                    matched_count=1,
                    created_at=now - timedelta(hours=2 - index),
                )
            )

    listed = (await client.get("/api/v1/projects/one-name/alert-destinations")).json()
    rule = listed[0]["rules"][0]
    monitor = (await client.get(f"/api/v1/projects/one-name/monitors/{rule_id}")).json()

    assert rule["total_deliveries"] == 2
    assert monitor["total_deliveries"] == rule["total_deliveries"]
    assert "delivery_count" not in rule
    # ...and the health field the frontend string-matches agrees across both.
    assert rule["last_delivery_status"] == "failed"
    assert monitor["last_delivery_status"] == rule["last_delivery_status"]

    # The loader itself hands back the ENUM, so the guarantee does not rest on
    # Pydantic coercing a bare string at the response boundary.
    async with TestSessionLocal() as session:
        health = await load_destination_health(session, [uuid.UUID(destination_id)])
    status_value = health[uuid.UUID(destination_id)].rules[uuid.UUID(rule_id)].last_delivery_status
    assert isinstance(status_value, AlertDeliveryStatus)
    assert status_value is AlertDeliveryStatus.failed
