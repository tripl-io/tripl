"""Every signal dispatch delivers or holds carries its incident's handle."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_pending_item import AlertPendingItem
from tripl.models.alert_rule import AlertRule
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.tests._alert_cadence import _BUCKET, _DAILY, _collect, _seed
from tripl.worker.tasks.metrics import dispatch as metrics_dispatch


@pytest.mark.parametrize("directions", [["spike"], ["spike", "drop", "spike"]])
@pytest.mark.parametrize(
    ("cron", "item_model"),
    [(None, AlertDeliveryItem), (_DAILY, AlertPendingItem)],
    ids=["delivered", "held"],
)
def test_every_item_carries_its_own_incident_handle(
    sync_session_factory: sessionmaker[Session],
    cron: str | None,
    item_model: type[AlertDeliveryItem] | type[AlertPendingItem],
    directions: list[str],
) -> None:
    """A lone signal and co-firing ones alike, one handle per scope and direction.

    The Inbox lists only items with a handle, so one without it can never be
    acknowledged, muted or resolved.
    """
    with sync_session_factory() as session:
        project, config, _destinations, _event_type = _seed(session, cron=cron)
        rule_id = session.execute(select(AlertRule.id)).scalar_one()
        expected = {}
        for index, direction in enumerate(directions):
            event_type = EventType(
                id=uuid.uuid4(),
                project_id=project.id,
                name=f"page_{index}",
                display_name=f"Page {index}",
                description="",
            )
            session.add(event_type)
            session.flush()
            session.add_all(
                [
                    EventMetric(
                        id=uuid.uuid4(),
                        scan_config_id=config.id,
                        event_type_id=event_type.id,
                        bucket=_BUCKET,
                        count=200,
                    ),
                    MetricAnomaly(
                        id=uuid.uuid4(),
                        scan_config_id=config.id,
                        event_type_id=event_type.id,
                        scope_type="event_type",
                        scope_ref=str(event_type.id),
                        bucket=_BUCKET,
                        direction=direction,
                        actual_count=200.0,
                        expected_count=10.0 if direction == "spike" else 1000.0,
                        stddev=1.0,
                        z_score=10.0 if direction == "spike" else -10.0,
                    ),
                ]
            )
            expected[str(event_type.id)] = metrics_dispatch._correlation_group_id(
                scan_config_id=config.id,
                rule_id=rule_id,
                scope_type="event_type",
                scope_ref=str(event_type.id),
                direction=direction,
            )
        session.commit()

    _collect(sync_session_factory, config.id)

    with sync_session_factory() as session:
        items = session.execute(select(item_model)).scalars().all()
        assert len(items) == len(directions)
        assert {item.scope_ref: item.correlation_group_id for item in items} == expected
        assert len(set(expected.values())) == len(directions)
