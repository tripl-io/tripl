"""The weekly digest's top anomalies are named, never printed as row ids."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.domain_enums import MetricScopeType
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.tests.test_alert_message_content import (
    _NOW,
    _add_catalog_metric,
    _seed_digest_project,
    _top_anomaly_lines,
    sync_session_factory,
)
from tripl.worker.tasks.alerts_messages import _build_plan_digest_message

__all__ = ["sync_session_factory"]


@pytest.mark.parametrize(
    ("scope_type", "label"),
    [
        (MetricScopeType.project_total, "All events"),
        (MetricScopeType.event_type, "Screen views"),
        (MetricScopeType.event, "checkout_done"),
        (MetricScopeType.metric, "Signup conversion"),
    ],
)
def test_every_anomaly_scope_is_named(
    sync_session_factory: sessionmaker[Session],
    scope_type: MetricScopeType,
    label: str,
) -> None:
    with sync_session_factory() as session:
        project, scan = _seed_digest_project(session, name="Checkout")
        event_type = EventType(
            id=uuid.uuid4(), project_id=project.id, name="screen", display_name="Screen views"
        )
        session.add(event_type)
        session.flush()
        event = Event(
            id=uuid.uuid4(),
            project_id=project.id,
            event_type_id=event_type.id,
            name="checkout_done",
        )
        session.add(event)
        metric = _add_catalog_metric(session, project, display_name="Signup conversion")
        is_metric = scope_type is MetricScopeType.metric
        ref = {
            MetricScopeType.project_total: scan.id,
            MetricScopeType.event_type: event_type.id,
            MetricScopeType.event: event.id,
            MetricScopeType.metric: metric.id,
        }[scope_type]
        session.add(
            MetricAnomaly(
                id=uuid.uuid4(),
                scan_config_id=None if is_metric else scan.id,
                scope_type=scope_type.value,
                scope_ref=str(ref),
                event_id=event.id if scope_type is MetricScopeType.event else None,
                event_type_id=(event_type.id if scope_type is MetricScopeType.event_type else None),
                bucket=_NOW - timedelta(days=1),
                direction="drop",
                actual_count=0.0,
                expected_count=812.0,
                stddev=1.0,
                z_score=-9.0,
            )
        )
        session.commit()

        message = _build_plan_digest_message(session, project=project, now=_NOW)

    source = "catalog" if is_metric else "Checkout scan"
    assert _top_anomaly_lines(message) == [
        f"- {source} {scope_type.value}:{label} drop actual=0.0 expected=812.0"
    ]
    assert str(ref) not in message
