"""Destinations, rules, deliveries and inbox incidents, for alerting tests."""

import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient

from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.scan_config import ScanConfig
from tripl.tests._anomaly_settings import set_anomaly_settings
from tripl.tests._factories import seed_delivery
from tripl.tests.conftest import TestSessionLocal


def _telegram_units(text: str) -> int:
    """Length the way Telegram counts it.

    The 4096 ceiling — like the entity offsets in the same API — is counted in
    UTF-16 code units, so anything outside the BMP costs two and ``len`` (code
    points) under-counts it.
    """
    return len(text.encode("utf-16-le")) // 2


def _seed_telegram_length_case(
    sync_session_factory,
    *,
    item_count: int,
    message_template: str,
    ai_explanation_enabled: bool = False,
    suffix: str = "",
) -> tuple[str, list[str]]:
    """One pending Telegram delivery whose items are the size live ones are.

    The optional details/monitoring lines are what make a real item ~330
    characters (97-389 across the deliveries this instance has sent), so the
    URLs carry the production shape rather than None. Returns the delivery id
    and every item's scope_name, in seeded order.

    ``suffix`` distinguishes a SECOND seeding in the same database. Both
    ``data_sources.name`` (uq_data_source_name) and ``projects.slug`` are unique
    across the whole database, so a test that seeds two deliveries into one
    engine — a resume beside its control, say — dies on an IntegrityError from
    the fixture rather than on the thing it set out to measure. The default is
    empty, so every existing caller seeds exactly the names it always did.
    """
    # Zero-padded so no scope name is a prefix of another and the "delivered
    # exactly once" count cannot match ":1" inside ":10".
    scope_names = [
        f"acme_ios:map:layer_switch:precipitation_overlay:{index:03d}"
        for index in range(item_count)
    ]
    base_url = "https://tripl.example.com/p/acme-ios"
    delivery_id = seed_delivery(
        sync_session_factory,
        channel="telegram",
        project={"name": f"Alert Runtime{suffix}", "slug": f"alert-runtime{suffix}"},
        scan={"name": f"Runtime Scan{suffix}"},
        destination={"name": "Ops Bot"},
        rule={
            "message_template": message_template,
            "ai_explanation_enabled": ai_explanation_enabled,
        },
        items=[
            {
                "scope_ref": f"event-{index}",
                "scope_name": scope_name,
                "actual_count": 15403,
                "expected_count": 32048,
                "absolute_delta": 16645,
                "percent_delta": 51.9,
                "details_path": f"{base_url}/monitoring/event/{uuid.uuid4()}",
                "monitoring_path": f"{base_url}/events/detail/{uuid.uuid4()}",
            }
            for index, scope_name in enumerate(scope_names)
        ],
    )
    return delivery_id, scope_names


def _retry_from_inbox(sync_session_factory, delivery_id: str) -> None:
    """What ``retry_delivery`` does to the row before re-enqueueing the task.

    Kept in the same shape as ``services/alerting/alerting_deliveries.retry_delivery``
    (failed -> pending, error and sent_at cleared, attempt budget reset) so the
    resume below is exercised through the state the Inbox button really leaves.
    """
    with sync_session_factory() as session:
        delivery = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert delivery is not None
        assert delivery.status == AlertDeliveryStatus.failed.value
        delivery.status = AlertDeliveryStatus.pending.value
        delivery.error_message = None
        delivery.sent_at = None
        delivery.dispatch_attempts = 0
        session.commit()


def _build_rule(**overrides: object) -> AlertRule:
    defaults: dict[str, object] = {
        "id": uuid.uuid4(),
        "destination_id": uuid.uuid4(),
        "name": "Test rule",
        "enabled": True,
        "include_project_total": True,
        "include_event_types": True,
        "include_events": True,
        "include_schema_drifts": False,
        "include_distribution_drifts": False,
        "include_release_regressions": False,
        "notify_on_spike": True,
        "notify_on_drop": True,
        "min_percent_delta": 0.0,
        "min_absolute_delta": 0,
        "min_expected_count": 0,
        "cooldown_minutes": 60,
        "message_template": None,
        "items_template": None,
        "message_format": "plain",
    }
    defaults.update(overrides)
    rule = AlertRule(**defaults)
    rule.filters = []
    return rule


# Sentinel meaning "some scan, I don't care which": ``_build_anomaly`` swaps it
# for a fresh id. Deliberately distinct from an explicit ``None``, which is what
# a project-global (``metric``-scope) anomaly really carries on its row.
#
# A COOLDOWN TEST MUST NOT USE IT. The replay's cooldown key carries the scan
# partition, mirroring ``uq_alert_rule_state_scope``, so a fresh
# id per anomaly puts each one on its own clock and nothing is ever suppressed.
# Pass one explicit ``scan_config_id`` to every anomaly that shares a clock.
_ANY_SCAN_CONFIG = uuid.UUID("00000000-0000-0000-0000-0000000000ff")


def _build_anomaly(
    bucket: datetime,
    *,
    scope_type: str = "event",
    scope_ref: str | None = None,
    direction: str = "spike",
    actual_count: int = 100,
    expected_count: float = 10.0,
    scan_config_id: uuid.UUID | None = _ANY_SCAN_CONFIG,
) -> object:
    from tripl.models.metric_anomaly import MetricAnomaly

    return MetricAnomaly(
        id=uuid.uuid4(),
        scan_config_id=(uuid.uuid4() if scan_config_id == _ANY_SCAN_CONFIG else scan_config_id),
        scope_type=scope_type,
        scope_ref=scope_ref or str(uuid.uuid4()),
        event_id=None,
        event_type_id=None,
        bucket=bucket,
        actual_count=actual_count,
        expected_count=expected_count,
        stddev=1.0,
        z_score=5.0,
        direction=direction,
    )


def _metric_scope_delivery_item(
    *,
    scope_ref: str | None = None,
    actual: float,
    expected: float,
    delta: float,
) -> AlertDeliveryItem:
    return AlertDeliveryItem(
        id=uuid.uuid4(),
        delivery_id=uuid.uuid4(),
        scope_type="metric",
        scope_ref=scope_ref or str(uuid.uuid4()),
        scope_name="Signup CR",
        event_id=None,
        event_type_id=None,
        bucket=datetime(2026, 5, 1, 12, tzinfo=UTC),
        direction="spike",
        actual_count=actual,
        expected_count=expected,
        absolute_delta=delta,
        percent_delta=100.0,
    )


async def _seed_destination_rule_delivery(
    project_id: uuid.UUID,
    *,
    status: str,
    error_message: str | None = None,
    dispatch_attempts: int = 0,
) -> tuple[str, str, str]:
    """Insert a data source, scan, destination, rule and one delivery.

    Returns ``(delivery_id, destination_id, rule_id)`` as strings.
    """
    async with TestSessionLocal() as session:
        data_source = DataSource(
            id=uuid.uuid4(),
            name="Retry DS",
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
            project_id=project_id,
            name="Retry Scan",
            base_query="SELECT * FROM events",
            time_column="created_at",
            cardinality_threshold=100,
            interval="1h",
        )
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=project_id,
            type="slack",
            name="Retry Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            name="Retry Rule",
            enabled=True,
        )
        delivery = AlertDelivery(
            id=uuid.uuid4(),
            project_id=project_id,
            scan_config_id=scan_config.id,
            destination_id=destination.id,
            rule_id=rule.id,
            channel="slack",
            status=status,
            matched_count=1,
            error_message=error_message,
            dispatch_attempts=dispatch_attempts,
        )
        session.add_all([data_source, scan_config, destination, rule])
        # Flush parents before the delivery child: the unit of work has no ORM
        # relationship ordering the delivery after its scan_config, so a single
        # flush inserts it first and trips the FK under SQLite (matches Postgres).
        await session.flush()
        session.add(delivery)
        await session.commit()
        return str(delivery.id), str(destination.id), str(rule.id)


async def _seed_inbox_fixture(
    project_id: uuid.UUID,
    *,
    rule_names: tuple[str, ...] = ("Rule",),
) -> tuple[uuid.UUID, list[uuid.UUID], uuid.UUID]:
    """Insert the infra an inbox group hangs off.

    Returns ``(scan_config_id, rule_ids, destination_id)``.
    """
    async with TestSessionLocal() as session:
        data_source = DataSource(
            name="Inbox DS",
            db_type="clickhouse",
            host="localhost",
            port=8123,
            database_name="default",
            username="default",
            password_encrypted="",
        )
        session.add(data_source)
        await session.flush()
        scan_config = ScanConfig(
            project_id=project_id,
            data_source_id=data_source.id,
            name="Inbox Scan",
            base_query="SELECT * FROM events",
            time_column="time",
            interval="1h",
            sigma_threshold=3.0,
            min_expected_count=10,
        )
        destination = AlertDestination(
            project_id=project_id,
            type="slack",
            name="Inbox Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        await set_anomaly_settings(
            session,
            project_id,
            anomaly_detection_enabled=True,
            sigma_threshold=3.0,
            min_expected_count=10,
        )
        session.add_all([scan_config, destination])
        await session.flush()
        rules = [
            AlertRule(destination_id=destination.id, name=name, enabled=True) for name in rule_names
        ]
        session.add_all(rules)
        await session.commit()
        return scan_config.id, [rule.id for rule in rules], destination.id


async def _seed_inbox_delivery(
    project_id: uuid.UUID,
    *,
    scan_config_id: uuid.UUID,
    destination_id: uuid.UUID,
    rule_id: uuid.UUID,
    created_at: datetime,
    items: list[dict[str, object]],
) -> uuid.UUID:
    """Insert one delivery with its items. ``created_at`` is set explicitly so a
    test can place a group inside or outside the inbox's lookback window."""
    async with TestSessionLocal() as session:
        delivery = AlertDelivery(
            project_id=project_id,
            scan_config_id=scan_config_id,
            destination_id=destination_id,
            rule_id=rule_id,
            status="sent",
            channel="slack",
            matched_count=len(items),
            created_at=created_at,
            updated_at=created_at,
        )
        session.add(delivery)
        await session.flush()
        for item in items:
            session.add(AlertDeliveryItem(delivery_id=delivery.id, **item))
        await session.commit()
        return delivery.id


def _inbox_item(
    *,
    scope_type: str,
    bucket: datetime,
    percent_delta: float,
    correlation_group_id: uuid.UUID,
    actual_count: float = 20,
    expected_count: float = 10,
    scope_name: str | None = None,
    scope_ref: str | None = None,
) -> dict[str, object]:
    return {
        "scope_type": scope_type,
        "scope_ref": scope_ref if scope_ref is not None else str(uuid.uuid4()),
        "scope_name": scope_name if scope_name is not None else f"{scope_type} scope",
        "bucket": bucket,
        "direction": "spike" if percent_delta >= 0 else "drop",
        "actual_count": actual_count,
        "expected_count": expected_count,
        "absolute_delta": actual_count - expected_count,
        "percent_delta": percent_delta,
        "correlation_group_id": correlation_group_id,
    }


async def _seed_inbox_groups(
    client: AsyncClient, slug: str, name: str, *, count: int
) -> list[uuid.UUID]:
    """One project holding ``count`` distinct, never-acted-on correlation groups.

    Never-acted-on ON PURPOSE: none of them has an ``AlertCorrelationState`` row
    until something acts on it, and that is what a real bulk selection is mostly
    made of. It is also the case the bulk route's id validation has to get right
    — validating on the presence of a state row would 404 every one of these.

    Deliveries are staggered an hour apart so the inbox ordering is deterministic
    and the returned list is newest-first, matching what the list endpoint hands
    the operator to tick.
    """
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": name, "slug": slug, "description": ""},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    now = datetime.now(UTC)
    group_ids: list[uuid.UUID] = []
    for index in range(count):
        group_id = uuid.uuid4()
        await _seed_inbox_delivery(
            project_id,
            scan_config_id=scan_config_id,
            destination_id=destination_id,
            rule_id=rule_ids[0],
            created_at=now - timedelta(hours=index + 1),
            items=[
                _inbox_item(
                    scope_type="event",
                    bucket=now - timedelta(hours=index + 1),
                    percent_delta=100.0 + index,
                    correlation_group_id=group_id,
                )
            ],
        )
        group_ids.append(group_id)
    return group_ids


async def _seed_slack_destination_with_rule(
    client: AsyncClient,
    slug: str,
    *,
    name: str = "Ops Slack",
    rule_name: str = "Volume rule",
) -> tuple[str, str]:
    """Create a real slack destination + rule THROUGH THE API.

    Through the API rather than by INSERT because the webhook has to be a value
    ``decrypt_value`` can read back — a hand-written ``webhook_url_encrypted``
    is not, and a test send would then fail for a reason no operator could hit.
    Returns ``(destination_id, rule_id)``.
    """
    destination_resp = await client.post(
        f"/api/v1/projects/{slug}/alert-destinations",
        json={
            "type": "slack",
            "name": name,
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T000/B000/XXX",
        },
    )
    assert destination_resp.status_code == 201
    destination_id = destination_resp.json()["id"]
    rule_resp = await client.post(
        f"/api/v1/projects/{slug}/alert-destinations/{destination_id}/rules",
        json={"name": rule_name, "enabled": True},
    )
    assert rule_resp.status_code == 201
    return destination_id, rule_resp.json()["id"]
