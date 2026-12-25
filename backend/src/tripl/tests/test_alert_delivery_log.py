"""The delivery log: listing, detail, filters and retry of a failed delivery."""

import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient

from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.scan_config import ScanConfig
from tripl.tests._alert_world import _seed_destination_rule_delivery
from tripl.tests.conftest import TestSessionLocal


@pytest.mark.asyncio
async def test_alert_deliveries_filter_by_incident_and_reach_the_ungrouped(
    client: AsyncClient,
) -> None:
    """Deliveries are listed under the incident they belong to, and the ones with
    no incident stay reachable.

    The alerting page folds "what was sent" into the incident card so the actions
    sit next to the alert instead of in a second panel further up.
    That needs a per-incident query — and, because ``correlation_group_id`` is
    nullable, a way to ask for the rows no incident id can select. Without the
    second filter, nesting would quietly drop every ungrouped delivery (rows that
    predate correlation, at minimum) and the audit trail would be incomplete
    while looking complete.
    """
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Incident Nesting", "slug": "incident-nesting", "description": ""},
    )
    assert project_resp.status_code == 201
    project_id = project_resp.json()["id"]
    group_id = uuid.uuid4()

    async with TestSessionLocal() as session:
        data_source = DataSource(
            id=uuid.uuid4(),
            name="Nesting DS",
            db_type="clickhouse",
            host="localhost",
            port=8123,
            database_name="default",
            username="default",
            password_encrypted="",
        )
        scan_config = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=data_source.id,
            project_id=uuid.UUID(project_id),
            name="Nesting Scan",
            base_query="SELECT * FROM events",
            time_column="created_at",
            cardinality_threshold=100,
            interval="1h",
        )
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=uuid.UUID(project_id),
            type="slack",
            name="Nesting Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            name="Nesting Rule",
            enabled=True,
        )

        # The incident lives on the ITEM, not the delivery — one message can carry
        # rows from several incidents — so each fixture is a delivery plus the one
        # item that places it.
        def _delivery(preview: str) -> AlertDelivery:
            return AlertDelivery(
                id=uuid.uuid4(),
                project_id=uuid.UUID(project_id),
                scan_config_id=scan_config.id,
                destination_id=destination.id,
                rule_id=rule.id,
                channel="slack",
                status="sent",
                matched_count=1,
                payload_snapshot={"preview": preview},
                sent_at=datetime(2026, 4, 11, 10, tzinfo=UTC),
            )

        def _item(
            delivery: AlertDelivery, correlation_group_id: uuid.UUID | None
        ) -> AlertDeliveryItem:
            return AlertDeliveryItem(
                id=uuid.uuid4(),
                delivery_id=delivery.id,
                scope_type="event",
                scope_ref="event-1",
                scope_name="purchase:success",
                event_id=None,
                event_type_id=None,
                bucket=datetime(2026, 4, 11, 9, tzinfo=UTC),
                direction="drop",
                actual_count=10,
                expected_count=20,
                absolute_delta=10,
                percent_delta=50,
                correlation_group_id=correlation_group_id,
            )

        grouped = _delivery("belongs to the incident")
        other_incident = _delivery("a different incident")
        orphan = _delivery("no incident at all")

        session.add_all([data_source, scan_config, destination, rule])
        await session.flush()
        session.add_all([grouped, other_incident, orphan])
        await session.flush()
        session.add_all(
            [
                _item(grouped, group_id),
                _item(other_incident, uuid.uuid4()),
                # Older shape: an item with no incident at all.
                _item(orphan, None),
            ]
        )
        await session.commit()

    unfiltered = await client.get("/api/v1/projects/incident-nesting/alert-deliveries")
    assert unfiltered.status_code == 200
    assert unfiltered.json()["total"] == 3

    scoped = await client.get(
        "/api/v1/projects/incident-nesting/alert-deliveries",
        params={"correlation_group_id": str(group_id)},
    )
    assert scoped.status_code == 200
    scoped_body = scoped.json()
    assert scoped_body["total"] == 1
    assert scoped_body["items"][0]["payload_snapshot"]["preview"] == "belongs to the incident"

    ungrouped = await client.get(
        "/api/v1/projects/incident-nesting/alert-deliveries",
        params={"ungrouped": "true"},
    )
    assert ungrouped.status_code == 200
    ungrouped_body = ungrouped.json()
    assert ungrouped_body["total"] == 1
    assert ungrouped_body["items"][0]["payload_snapshot"]["preview"] == "no incident at all"

    # Asking for both is contradictory — a delivery in the group necessarily has
    # a grouped item, which `ungrouped` excludes — so it can only ever match zero
    # rows. Say so, rather than returning an empty list a caller would read as
    # "this incident sent nothing".
    conflicting = await client.get(
        "/api/v1/projects/incident-nesting/alert-deliveries",
        params={"correlation_group_id": str(group_id), "ungrouped": "true"},
    )
    assert conflicting.status_code == 422
    assert "mutually exclusive" in str(conflicting.json()["detail"])


async def test_alert_delivery_list_and_detail(client: AsyncClient) -> None:
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Alert Audit", "slug": "alert-audit", "description": ""},
    )
    assert project_resp.status_code == 201
    project_id = project_resp.json()["id"]

    async with TestSessionLocal() as session:
        data_source = DataSource(
            id=uuid.uuid4(),
            name="Audit DS",
            db_type="clickhouse",
            host="localhost",
            port=8123,
            database_name="default",
            username="default",
            password_encrypted="",
        )
        scan_config = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=data_source.id,
            project_id=uuid.UUID(project_id),
            name="Audit Scan",
            base_query="SELECT * FROM events",
            time_column="created_at",
            cardinality_threshold=100,
            interval="1h",
        )
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=uuid.UUID(project_id),
            type="slack",
            name="Audit Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            name="Audit Rule",
            enabled=True,
        )
        delivery = AlertDelivery(
            id=uuid.uuid4(),
            project_id=uuid.UUID(project_id),
            scan_config_id=scan_config.id,
            destination_id=destination.id,
            rule_id=rule.id,
            channel="slack",
            status="sent",
            matched_count=1,
            payload_snapshot={"preview": "one alert"},
            sent_at=datetime(2026, 4, 11, 10, tzinfo=UTC),
        )
        item = AlertDeliveryItem(
            id=uuid.uuid4(),
            delivery_id=delivery.id,
            scope_type="event",
            scope_ref="event-1",
            scope_name="purchase:success",
            event_id=None,
            event_type_id=None,
            bucket=datetime(2026, 4, 11, 9, tzinfo=UTC),
            direction="drop",
            actual_count=10,
            expected_count=20,
            absolute_delta=10,
            percent_delta=50,
            details_path="http://localhost:5173/p/alert-audit/monitoring/event/event-1",
            monitoring_path="http://localhost:5173/p/alert-audit/monitoring/event/event-1",
        )
        # Flush each FK level before its children (parents -> delivery -> item);
        # the unit of work has no ORM relationship ordering them, so a single
        # flush inserts children first and trips the FK under SQLite.
        session.add_all([data_source, scan_config, destination, rule])
        await session.flush()
        session.add(delivery)
        await session.flush()
        session.add(item)
        await session.commit()
        delivery_id = str(delivery.id)
        destination_id = str(destination.id)

    list_resp = await client.get(
        f"/api/v1/projects/alert-audit/alert-deliveries?channel=slack&destination_id={destination_id}"
    )
    assert list_resp.status_code == 200
    body = list_resp.json()
    assert body["total"] == 1
    assert body["items"][0]["destination_name"] == "Audit Slack"
    assert body["items"][0]["rule_name"] == "Audit Rule"

    detail_resp = await client.get(f"/api/v1/projects/alert-audit/alert-deliveries/{delivery_id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["items"][0]["direction"] == "drop"
    assert detail["items"][0]["monitoring_path"].endswith("/monitoring/event/event-1")


@pytest.mark.asyncio
async def test_retry_failed_delivery_resets_and_re_enqueues(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tripl.worker.tasks.alerts import send_alert_delivery

    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Retry", "slug": "alert-retry", "description": ""},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])

    delivery_id, _destination_id, _rule_id = await _seed_destination_rule_delivery(
        project_id,
        status="failed",
        error_message="boom",
        dispatch_attempts=3,
    )

    enqueued: list[str] = []
    monkeypatch.setattr(send_alert_delivery, "delay", lambda did: enqueued.append(did))

    resp = await client.post(f"/api/v1/projects/alert-retry/alert-deliveries/{delivery_id}/retry")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "pending"
    assert body["error_message"] is None
    assert enqueued == [delivery_id]

    async with TestSessionLocal() as session:
        persisted = await session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.pending.value
        assert persisted.error_message is None
        assert persisted.sent_at is None
        # Manual retry hands the reaper a clean attempt budget.
        assert persisted.dispatch_attempts == 0


@pytest.mark.asyncio
async def test_retry_non_failed_delivery_conflicts(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tripl.worker.tasks.alerts import send_alert_delivery

    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Retry Sent", "slug": "alert-retry-sent", "description": ""},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])

    delivery_id, _destination_id, _rule_id = await _seed_destination_rule_delivery(
        project_id,
        status="sent",
    )

    enqueued: list[str] = []
    monkeypatch.setattr(send_alert_delivery, "delay", lambda did: enqueued.append(did))

    resp = await client.post(
        f"/api/v1/projects/alert-retry-sent/alert-deliveries/{delivery_id}/retry"
    )
    assert resp.status_code == 409
    # A sent delivery must never be re-dispatched.
    assert enqueued == []


@pytest.mark.asyncio
async def test_retry_unknown_delivery_returns_404(client: AsyncClient) -> None:
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Retry 404", "slug": "alert-retry-404", "description": ""},
    )
    assert project_resp.status_code == 201

    resp = await client.post(
        f"/api/v1/projects/alert-retry-404/alert-deliveries/{uuid.uuid4()}/retry"
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_alert_deliveries_reject_unknown_status_and_channel(client: AsyncClient) -> None:
    """Both bind against PostgreSQL enums: an unknown value is a 422, not the driver's 500."""
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Delivery Enums", "slug": "delivery-enums", "description": ""},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])

    await _seed_destination_rule_delivery(project_id, status=AlertDeliveryStatus.sent.value)

    base = "/api/v1/projects/delivery-enums/alert-deliveries"
    for params in ({"status": "BOGUS"}, {"channel": "BOGUS"}):
        rejected = await client.get(base, params=params)
        assert rejected.status_code == 422, f"{params} was accepted: {rejected.text}"

    # Every member that worked before still selects its rows.
    for status in AlertDeliveryStatus:
        accepted = await client.get(base, params={"status": status.value})
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["total"] == (1 if status is AlertDeliveryStatus.sent else 0)

    by_channel = await client.get(base, params={"channel": "slack"})
    assert by_channel.status_code == 200
    assert by_channel.json()["total"] == 1

    other_channel = await client.get(base, params={"channel": "telegram"})
    assert other_channel.status_code == 200
    assert other_channel.json()["total"] == 0
