"""A delivered item says what was delivered, and whether the series still agrees.

Anomaly rows are deleted and rewritten on every collection. In the case behind
this test a digest carried five lines about one 0-or-burst event; a day later
four of those five buckets were no longer flagged in the stored series, and
the incident page showed the delivered row beside an unmarked point with
nothing to say which to believe. The delivery detail now carries the delivered
verdict's detection time and history beside a ``still_flagged`` answer.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient

from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.metric_anomaly import ANOMALY_RETENTION_DAYS, MetricAnomaly
from tripl.models.scan_config import ScanConfig
from tripl.tests.conftest import TestSessionLocal

_NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
# Two hours apart, like a drop and the burst after it.
_DROP_AT = _NOW - timedelta(hours=20)
_SPIKE_AT = _NOW - timedelta(hours=18)
_DETECTED_AT = _NOW - timedelta(hours=17, minutes=55)
_FIRST_SENT = _NOW - timedelta(days=100)


def _item(
    delivery_id: uuid.UUID,
    name: str,
    *,
    scope_type: str = "event",
    scope_ref: str | None = None,
    bucket: datetime,
    direction: str,
    actual: float,
    expected: float,
) -> AlertDeliveryItem:
    return AlertDeliveryItem(
        id=uuid.uuid4(),
        delivery_id=delivery_id,
        scope_type=scope_type,
        scope_ref=scope_ref or str(uuid.uuid4()),
        scope_name=name,
        bucket=bucket,
        direction=direction,
        actual_count=actual,
        expected_count=expected,
        absolute_delta=abs(actual - expected),
        percent_delta=abs(actual - expected) / expected * 100,
        correlation_group_id=uuid.uuid4(),
        detected_at=_DETECTED_AT,
        group_prior_deliveries=34,
        group_first_delivered_at=_FIRST_SENT,
    )


def _anomaly(
    config_id: uuid.UUID | None, item: AlertDeliveryItem, *, direction: str | None = None
) -> MetricAnomaly:
    return MetricAnomaly(
        id=uuid.uuid4(),
        scan_config_id=config_id,
        scope_type=item.scope_type,
        scope_ref=item.scope_ref,
        bucket=item.bucket,
        actual_count=item.actual_count,
        expected_count=item.expected_count,
        stddev=1.0,
        z_score=-9.0,
        direction=direction or item.direction,
    )


async def test_the_detail_says_which_delivered_buckets_a_re_score_cleared(
    client: AsyncClient,
) -> None:
    slug = "verdicts"
    created = await client.post(
        "/api/v1/projects", json={"name": slug, "slug": slug, "description": ""}
    )
    assert created.status_code == 201, created.text
    project_id = uuid.UUID(created.json()["id"])

    async with TestSessionLocal() as session:
        data_source = DataSource(
            id=uuid.uuid4(),
            name="DS verdicts",
            db_type="clickhouse",
            host="localhost",
            port=8123,
            database_name="default",
            username="default",
            password_encrypted="",
        )
        session.add(data_source)
        await session.flush()
        config = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=data_source.id,
            project_id=project_id,
            name="App events",
            base_query="SELECT * FROM events",
            time_column="created_at",
            cardinality_threshold=100,
            interval="1h",
        )
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=project_id,
            type="slack",
            name="Slack",
            enabled=True,
            webhook_url_encrypted="secret",
            delivery_schedule_cron="0 9 * * *",
        )
        session.add_all([config, destination])
        await session.flush()
        rule = AlertRule(id=uuid.uuid4(), destination_id=destination.id, name="Rule")
        session.add(rule)
        await session.flush()
        delivery = AlertDelivery(
            id=uuid.uuid4(),
            project_id=project_id,
            scan_config_id=config.id,
            destination_id=destination.id,
            rule_id=rule.id,
            channel="slack",
            status="sent",
            matched_count=5,
            payload_snapshot={"digest": True},
            sent_at=_NOW,
        )
        session.add(delivery)
        await session.flush()
        slider = str(uuid.uuid4())
        kept = _item(
            delivery.id,
            "slider_moved",
            scope_ref=slider,
            bucket=_SPIKE_AT,
            direction="spike",
            actual=581,
            expected=110.4,
        )
        cleared = _item(
            delivery.id,
            "slider_moved",
            scope_ref=slider,
            bucket=_DROP_AT,
            direction="drop",
            actual=0,
            expected=520.8,
        )
        flipped = _item(
            delivery.id,
            "screen_view",
            bucket=_SPIKE_AT,
            direction="spike",
            actual=278,
            expected=102.1,
        )
        metric = _item(
            delivery.id,
            "conversions",
            scope_type="metric",
            bucket=_DROP_AT,
            direction="drop",
            actual=3,
            expected=12,
        )
        drift = _item(
            delivery.id,
            "app.price",
            scope_type="schema",
            bucket=_DROP_AT,
            direction="spike",
            actual=1,
            expected=1,
        )
        aged = _item(
            delivery.id,
            "old_event",
            bucket=_NOW - timedelta(days=ANOMALY_RETENTION_DAYS + 1),
            direction="drop",
            actual=0,
            expected=50,
        )
        session.add_all([kept, cleared, flipped, metric, drift, aged])
        session.add_all(
            [
                _anomaly(config.id, kept),
                # The re-score still flags this bucket, but the other way round.
                _anomaly(config.id, flipped, direction="drop"),
                # A project-wide metric: its anomaly carries no scan config.
                _anomaly(None, metric),
            ]
        )
        await session.commit()
        ids = {
            "kept": kept.id,
            "cleared": cleared.id,
            "flipped": flipped.id,
            "metric": metric.id,
            "drift": drift.id,
            "aged": aged.id,
        }

    response = await client.get(f"/api/v1/projects/{slug}/alert-deliveries/{delivery.id}")
    assert response.status_code == 200, response.text
    by_id = {item["id"]: item for item in response.json()["items"]}
    verdict = {name: by_id[str(item_id)]["still_flagged"] for name, item_id in ids.items()}

    assert verdict == {
        "kept": True,
        "cleared": False,
        # Still an anomaly, just the other way: "no longer flagged" would be
        # wrong, so there is no verdict to show.
        "flipped": None,
        "metric": True,
        "drift": None,
        "aged": None,
    }
    # The delivered numbers, time and history are the row's own, whatever
    # the series says now.
    cleared_row = by_id[str(ids["cleared"])]
    assert cleared_row["actual_count"] == 0
    assert cleared_row["expected_count"] == 520.8
    assert cleared_row["direction"] == "drop"
    assert cleared_row["group_prior_deliveries"] == 34
    assert datetime.fromisoformat(cleared_row["detected_at"]).replace(tzinfo=UTC) == _DETECTED_AT
    assert (
        datetime.fromisoformat(cleared_row["group_first_delivered_at"]).replace(tzinfo=UTC)
        == _FIRST_SENT
    )


async def test_the_rule_contract_says_a_schedule_overrides_the_cooldown(
    client: AsyncClient,
) -> None:
    schema = (await client.get("/openapi.json")).json()["components"]["schemas"]

    for name in ("AlertRuleCreate", "AlertRuleUpdate", "AlertRuleResponse"):
        description = schema[name]["properties"]["cooldown_minutes"].get("description", "")
        assert "delivery schedule" in description, name
