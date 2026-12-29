"""Revision ``d6a1e8c3f5b2`` moves value-drift incidents to their project-global ids.

Runs only the data step; ``test_variable_value_drift_scans_pg`` runs the whole revision.
"""

from __future__ import annotations

import importlib.util
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.models.alert_correlation_state import AlertCorrelationState
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_pending_item import AlertPendingItem
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_state import AlertRuleState
from tripl.models.data_source import DataSource
from tripl.models.incident_summary import IncidentSummary
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.worker_queue import WorkerJob
from tripl.outbound.pagerduty import (
    DEDUP_KEYS_SNAPSHOT_KEY,
    RESOLVED_KEYS_SNAPSHOT_KEY,
    pagerduty_dedup_key,
)
from tripl.services.alerting.rule_state_closing import correlation_group_id
from tripl.worker.tasks import alerts as alerts_task
from tripl.worker.tasks import alerts_pagerduty

NOW = datetime.now(UTC)
_MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "alembic"
    / "versions"
    / "d6a1e8c3f5b2_variable_value_drift_scans.py"
)


def _rekey(session: Session) -> None:
    spec = importlib.util.spec_from_file_location("_variable_value_drift_scans", _MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    session.commit()
    module._rekey_incidents(session.connection())
    session.commit()
    session.expire_all()


@dataclass
class _World:
    session: Session
    project: Project
    scans: list[ScanConfig]
    destination: AlertDestination
    rule: AlertRule
    drift_ref: str

    def group(self, scan: ScanConfig | None, scope_type: str = "variable_value_drift") -> uuid.UUID:
        return correlation_group_id(
            scan_config_id=scan.id if scan is not None else None,
            rule_id=self.rule.id,
            scope_type=scope_type,
            scope_ref=self.drift_ref,
            direction="spike",
        )

    def deliver(
        self,
        group_id: uuid.UUID,
        snapshot: dict[str, Any],
        scope_type: str = "variable_value_drift",
    ) -> AlertDeliveryItem:
        delivery = AlertDelivery(
            id=uuid.uuid4(),
            project_id=self.project.id,
            scan_config_id=self.scans[0].id,
            destination_id=self.destination.id,
            rule_id=self.rule.id,
            status="sent",
            channel=self.destination.type,
            payload_snapshot=snapshot,
        )
        self.session.add(delivery)
        self.session.flush()
        item = AlertDeliveryItem(
            id=uuid.uuid4(),
            delivery_id=delivery.id,
            scope_type=scope_type,
            scope_ref=self.drift_ref,
            scope_name="signup.plan",
            bucket=NOW,
            direction="spike",
            actual_count=2,
            expected_count=0,
            absolute_delta=2,
            percent_delta=0,
            details_path=f"https://t.example/alerting/x?item=y&incident={group_id}",
            correlation_group_id=group_id,
        )
        self.session.add(item)
        self.session.flush()
        return item

    def decide(self, group_id: uuid.UUID, status: str, **fields: Any) -> None:
        self.session.add(
            AlertCorrelationState(
                id=uuid.uuid4(),
                project_id=self.project.id,
                correlation_group_id=group_id,
                status=status,
                **fields,
            )
        )

    def decisions(self) -> dict[uuid.UUID, str]:
        return {
            row.correlation_group_id: str(row.status)
            for row in self.session.scalars(select(AlertCorrelationState))
        }


# The migration under test updates this table, which the models no longer hold.
_owner_notifications = sa.Table(
    "alert_owner_notifications",
    sa.MetaData(),
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("project_id", sa.Uuid(), nullable=False),
    sa.Column("correlation_group_id", sa.Uuid(), nullable=True),
    sa.Column("target_key", sa.String(512), nullable=True),
    sa.Column("email", sa.String(320), nullable=False),
    sa.Column("source", sa.String(16), nullable=False),
)


@pytest.fixture(params=["slack"])
def world(request: pytest.FixtureRequest, sync_session: Session) -> _World:
    session = sync_session
    _owner_notifications.create(session.connection(), checkfirst=True)
    project = Project(id=uuid.uuid4(), name="Shop", slug=f"shop-{uuid.uuid4().hex[:6]}")
    source = DataSource(
        id=uuid.uuid4(),
        name="wh",
        db_type="clickhouse",
        host="localhost",
        port=9000,
        database_name="db",
        username="u",
    )
    session.add_all([project, source])
    session.flush()
    scans = [
        ScanConfig(
            id=uuid.uuid4(),
            project_id=project.id,
            data_source_id=source.id,
            name=name,
            base_query="SELECT 1",
        )
        for name in ("ios", "android")
    ]
    destination = AlertDestination(
        id=uuid.uuid4(), project_id=project.id, type=request.param, name="Ops", enabled=True
    )
    session.add_all([*scans, destination])
    session.flush()
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name="VVD",
        include_variable_value_drifts=True,
    )
    session.add(rule)
    session.flush()
    return _World(session, project, scans, destination, rule, str(uuid.uuid4()))


def test_everything_keyed_by_an_incident_moves_to_the_new_id(world: _World) -> None:
    old, new = world.group(world.scans[0]), world.group(None)
    item = world.deliver(old, {})
    world.decide(old, "muted")
    world.session.add_all(
        [
            AlertPendingItem(
                id=uuid.uuid4(),
                project_id=world.project.id,
                destination_id=world.destination.id,
                rule_id=world.rule.id,
                scope_type="variable_value_drift",
                scope_ref=world.drift_ref,
                scope_name="signup.plan",
                bucket=NOW,
                direction="spike",
                actual_count=2,
                expected_count=0,
                correlation_group_id=old,
            ),
            IncidentSummary(
                id=uuid.uuid4(),
                project_id=world.project.id,
                correlation_group_id=old,
                facts_hash="x",
                facts=[],
                sentences=[],
            ),
        ]
    )
    world.session.execute(
        _owner_notifications.insert().values(
            id=uuid.uuid4(),
            project_id=world.project.id,
            correlation_group_id=old,
            target_key=f"incident:{old}",
            email="a@example.com",
            source="manual",
        )
    )

    _rekey(world.session)

    assert item.correlation_group_id == new
    assert item.details_path == f"https://t.example/alerting/x?item=y&incident={new}"
    assert world.decisions() == {new: "muted"}
    assert world.session.scalars(select(AlertPendingItem.correlation_group_id)).all() == [new]
    [notification] = world.session.execute(
        select(_owner_notifications.c.correlation_group_id, _owner_notifications.c.target_key)
    ).all()
    assert tuple(notification) == (new, f"incident:{new}")
    assert world.session.scalars(select(IncidentSummary)).all() == []
    assert world.session.scalars(select(WorkerJob)).all() == []


def test_other_scopes_keep_their_incident(world: _World) -> None:
    old = world.group(world.scans[0], "event")
    item = world.deliver(old, {}, "event")
    world.decide(old, "muted")

    _rekey(world.session)

    assert item.correlation_group_id == old
    assert world.decisions() == {old: "muted"}


@pytest.mark.parametrize(
    ("first", "second", "kept"),
    [
        (("open", {}), ("muted", {}), "muted"),
        (("acknowledged", {"acted_at": NOW}), ("muted", {}), "muted"),
        (("acknowledged", {}), ("open", {"acted_at": NOW}), "acknowledged"),
        (
            ("muted", {"muted_until": NOW - timedelta(hours=1)}),
            ("acknowledged", {}),
            "acknowledged",
        ),
        (
            ("resolved", {"acted_at": NOW - timedelta(days=1)}),
            ("acknowledged", {"acted_at": NOW}),
            "acknowledged",
        ),
    ],
)
@pytest.mark.parametrize("swap", [False, True])
def test_the_strongest_decision_of_two_scans_stays(
    world: _World,
    first: tuple[str, dict[str, Any]],
    second: tuple[str, dict[str, Any]],
    kept: str,
    swap: bool,
) -> None:
    pair = (second, first) if swap else (first, second)
    for scan, (status, fields) in zip(world.scans, pair, strict=True):
        world.deliver(world.group(scan), {})
        world.decide(world.group(scan), status, **fields)

    _rekey(world.session)

    assert world.decisions() == {world.group(None): kept}


@pytest.mark.parametrize("world", ["pagerduty"], indirect=True)
def test_an_open_page_is_resolved_under_the_key_it_was_sent_with(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = world.session
    old, new = world.group(world.scans[0]), world.group(None)
    item = world.deliver(old, {DEDUP_KEYS_SNAPSHOT_KEY: [pagerduty_dedup_key(old)]})
    world.decide(old, "acknowledged")
    session.add(
        AlertRuleState(
            id=uuid.uuid4(),
            rule_id=world.rule.id,
            scope_type="variable_value_drift",
            scope_ref=world.drift_ref,
            is_active=True,
            last_notified_at=NOW,
        )
    )

    _rekey(session)

    assert item.correlation_group_id == old
    assert world.decisions() == {new: "acknowledged", old: "resolved"}
    [state] = session.scalars(select(AlertRuleState))
    assert (state.is_active, state.last_notified_at) == (True, None)

    [job] = session.scalars(select(WorkerJob))
    assert job.task_name.endswith(alerts_task.resolve_pagerduty_incidents.__name__)
    assert job.organization_id == world.project.organization_id
    posted: list[str] = []
    monkeypatch.setattr(alerts_pagerduty, "decrypt_secret", lambda _value: "a" * 32)
    monkeypatch.setattr(
        alerts_pagerduty,
        "send_pagerduty_event",
        lambda body, *, routing_key: posted.append(body["dedup_key"]),
    )
    result = alerts_task.resolve_pagerduty_incidents(*job.args_json)
    assert result["sent"] == 1
    assert posted == [pagerduty_dedup_key(old)]


@pytest.mark.parametrize("world", ["pagerduty"], indirect=True)
def test_a_page_already_resolved_moves_like_any_delivery(world: _World) -> None:
    old = world.group(world.scans[0])
    keys = [pagerduty_dedup_key(old)]
    item = world.deliver(old, {DEDUP_KEYS_SNAPSHOT_KEY: keys, RESOLVED_KEYS_SNAPSHOT_KEY: keys})

    _rekey(world.session)

    assert item.correlation_group_id == world.group(None)
    assert world.session.scalars(select(WorkerJob)).all() == []


@pytest.mark.parametrize("world", ["pagerduty"], indirect=True)
def test_a_second_upgrade_keeps_one_decision_per_incident(world: _World) -> None:
    old, new = world.group(world.scans[0]), world.group(None)
    world.deliver(old, {DEDUP_KEYS_SNAPSHOT_KEY: [pagerduty_dedup_key(old)]})
    world.decide(old, "muted")

    _rekey(world.session)
    _rekey(world.session)

    assert world.decisions() == {new: "muted", old: "resolved"}
