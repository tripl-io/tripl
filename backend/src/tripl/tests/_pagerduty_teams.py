"""PagerDuty and Teams deliveries, with their posts captured."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.jobs.catalog import RESOLVE_PAGERDUTY_INCIDENTS
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.worker_queue import WorkerJob
from tripl.tests._sqlite import add_parents_first

ROUTING_KEY = "R0uT1nGkEy0123456789abcdefABCDEF"
TEAMS_URL = "https://contoso.example.com/webhookb2/abc/IncomingWebhook/def/ghi"

Posted = list[tuple[str, dict[str, Any]]]


def _capture_pagerduty(monkeypatch: pytest.MonkeyPatch, *, status: int = 202) -> Posted:
    posted: Posted = []

    def fake(url: str, body: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
        posted.append((url, body))
        return status, None

    monkeypatch.setattr("tripl.outbound.http.post_json_with_status", fake)
    return posted


QUEUED_RESOLVES = select(WorkerJob.args_json).where(
    WorkerJob.task_name == RESOLVE_PAGERDUTY_INCIDENTS.name
)


def _queued_resolves(factory: sessionmaker[Session]) -> list[list[Any]]:
    """The committed resolve jobs' arguments: ``[project_id, [group_id, ...]]``."""
    with factory() as session:
        return list(session.scalars(QUEUED_RESOLVES))


def _seed_delivery(
    session: Session,
    *,
    destination_type: str,
    group_ids: list[uuid.UUID | None],
    is_demo: bool = False,
    details_path: str | None = None,
) -> AlertDelivery:
    """One pending delivery with one item per entry of ``group_ids``."""
    project = Project(
        id=uuid.uuid4(),
        name="Checkout",
        slug=f"checkout-{uuid.uuid4().hex[:6]}",
        description="",
        is_demo=is_demo,
    )
    data_source = DataSource(
        id=uuid.uuid4(),
        name=f"DS {uuid.uuid4().hex[:6]}",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    scan = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=data_source.id,
        project_id=project.id,
        name="Events scan",
        base_query="SELECT * FROM events",
        time_column="created_at",
        cardinality_threshold=100,
        interval="1h",
    )
    # The test crypto layer is a passthrough, so plaintext round-trips.
    destination = AlertDestination(
        id=uuid.uuid4(),
        project_id=project.id,
        type=destination_type,
        name="Pager" if destination_type == "pagerduty" else "Teams",
        enabled=True,
        pagerduty_routing_key_encrypted=ROUTING_KEY if destination_type == "pagerduty" else None,
        pagerduty_severity="critical" if destination_type == "pagerduty" else None,
        teams_webhook_url_encrypted=TEAMS_URL if destination_type == "teams" else None,
    )
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name="Checkout drops",
        enabled=True,
        message_format="plain",
    )
    delivery = AlertDelivery(
        id=uuid.uuid4(),
        project_id=project.id,
        scan_config_id=scan.id,
        destination_id=destination.id,
        rule_id=rule.id,
        channel=destination_type,
        status="pending",
        matched_count=len(group_ids),
        payload_snapshot={},
    )
    items = [
        AlertDeliveryItem(
            id=uuid.uuid4(),
            delivery_id=delivery.id,
            scope_type="event",
            scope_ref=f"event-{index}",
            scope_name=f"checkout:step{index}",
            bucket=datetime(2026, 10, 1, 9, tzinfo=UTC),
            direction="drop",
            actual_count=10,
            expected_count=20,
            absolute_delta=10,
            percent_delta=50,
            details_path=details_path,
            monitoring_path=None,
            correlation_group_id=group_id,
        )
        for index, group_id in enumerate(group_ids)
    ]
    add_parents_first(session, [project, data_source, scan, destination, rule, delivery, *items])
    session.commit()
    return delivery
