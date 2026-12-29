"""PostgreSQL invariants for ``variable_value_drift_scans`` (revision ``d6a1e8c3f5b2``).

Verifies upgrade backfill from ``variable_value_drifts.scan_config_id``, collapsing
per-scan ``variable_value_drift`` alert states and pending items into the NULL-scan
partition, dropping ``variable_value_drifts.scan_config_id``, downgrade restoration
of the latest owner and FK, re-upgrade with existing decisions under the new id,
and ``ON DELETE CASCADE`` on both FKs of ``variable_value_drift_scans``.

Skipped when ``TRIPL_TEST_PG_URL`` is unset; fails when
``TRIPL_TEST_PG_REQUIRED=1`` cannot reach PostgreSQL (see
``test_alert_digest_concurrency_pg``).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.alert_correlation_state import AlertCorrelationState
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_pending_item import AlertPendingItem
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_state import AlertRuleState
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import MetricScopeType
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.variable import Variable
from tripl.models.variable_value_drift import VariableValueDrift, VariableValueDriftScan
from tripl.models.worker_queue import WorkerJob
from tripl.services.alerting.rule_state_closing import correlation_group_id
from tripl.tests._pg_url import _engine_or_skip

pytestmark = pytest.mark.pg_concurrency

_REVISION_ID = "d6a1e8c3f5b2"


def _migration_module() -> Any:
    backend_root = Path(__file__).resolve().parents[3]
    config = Config(str(backend_root / "alembic.ini"))
    config.set_main_option("script_location", str(backend_root / "alembic"))
    script = ScriptDirectory.from_config(config)
    rev = script.get_revision(_REVISION_ID)
    assert rev is not None
    return rev.module


@pytest.fixture
def pg_engine() -> Iterator[sa.Engine]:
    engine = _engine_or_skip()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def _incident_id(
    scan_config_id: uuid.UUID | None, rule_id: uuid.UUID, drift_id: uuid.UUID
) -> uuid.UUID:
    return correlation_group_id(
        scan_config_id=scan_config_id,
        rule_id=rule_id,
        scope_type=MetricScopeType.variable_value_drift.value,
        scope_ref=str(drift_id),
        direction="spike",
    )


def _seed_parents(
    session: Session,
) -> tuple[Project, ScanConfig, ScanConfig, Variable, Variable, Event, AlertDestination, AlertRule]:
    project = Project(
        id=uuid.uuid4(),
        name="VVD Scans PG",
        slug=f"vvd-scans-pg-{uuid.uuid4().hex[:8]}",
        description="",
        timezone="UTC",
    )
    ds = DataSource(
        id=uuid.uuid4(),
        name=f"DS {uuid.uuid4().hex[:8]}",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    session.add_all([project, ds])
    session.flush()
    scan_a = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=ds.id,
        project_id=project.id,
        name="iOS",
        base_query="SELECT 1",
    )
    scan_b = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=ds.id,
        project_id=project.id,
        name="Android",
        base_query="SELECT 1",
    )
    et = EventType(id=uuid.uuid4(), project_id=project.id, name="track", display_name="Track")
    var_a = Variable(id=uuid.uuid4(), project_id=project.id, name="plan", description="")
    var_b = Variable(id=uuid.uuid4(), project_id=project.id, name="tier", description="")
    destination = AlertDestination(
        id=uuid.uuid4(),
        project_id=project.id,
        type="slack",
        name="Ops",
        enabled=True,
        webhook_url_encrypted="secret",
    )
    session.add_all([scan_a, scan_b, et, var_a, var_b, destination])
    session.flush()
    event = Event(id=uuid.uuid4(), project_id=project.id, event_type_id=et.id, name="signup")
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name="VVD",
        enabled=True,
        include_variable_value_drifts=True,
    )
    session.add_all([event, rule])
    session.commit()
    return project, scan_a, scan_b, var_a, var_b, event, destination, rule


def test_migration_upgrade_backfill_downgrade_and_reupgrade(pg_engine: sa.Engine) -> None:
    """Round-trip d6a1e8c3f5b2 against live PostgreSQL with backfill and state collapse."""
    migration = _migration_module()
    factory = sessionmaker(pg_engine, expire_on_commit=False)

    # Start in the parent schema: scan_config_id on variable_value_drifts, no join table.
    with pg_engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
    insp = sa.inspect(pg_engine)
    assert "variable_value_drift_scans" not in insp.get_table_names()
    assert "scan_config_id" in {col["name"] for col in insp.get_columns("variable_value_drifts")}

    t0 = datetime(2026, 12, 1, 10, tzinfo=UTC)
    t1 = t0 + timedelta(hours=2)
    with factory() as session:
        project, scan_a, scan_b, var_a, var_b, event, destination, rule = _seed_parents(session)
        owned_id = uuid.uuid4()
        unowned_id = uuid.uuid4()
        session.execute(
            text(
                """
                INSERT INTO variable_value_drifts (
                    id, project_id, variable_id, event_id, scan_config_id,
                    observed_values, status, detected_at
                )
                VALUES
                    (:id1, :pid, :va, :eid, :sa, '["x"]', 'open', :t0),
                    (:id2, :pid, :vb, :eid, NULL, '["y"]', 'open', :t0)
                """
            ),
            {
                "id1": owned_id,
                "id2": unowned_id,
                "pid": project.id,
                "va": var_a.id,
                "vb": var_b.id,
                "eid": event.id,
                "sa": scan_a.id,
                "t0": t0,
            },
        )
        # Two scan-scoped alert_rule_states and alert_pending_items for the same drift.
        session.add_all(
            [
                AlertRuleState(
                    id=uuid.uuid4(),
                    rule_id=rule.id,
                    scan_config_id=scan_a.id,
                    scope_type=MetricScopeType.variable_value_drift.value,
                    scope_ref=str(owned_id),
                    is_active=True,
                    last_notified_at=t1,
                ),
                AlertRuleState(
                    id=uuid.uuid4(),
                    rule_id=rule.id,
                    scan_config_id=scan_b.id,
                    scope_type=MetricScopeType.variable_value_drift.value,
                    scope_ref=str(owned_id),
                    is_active=False,
                    last_notified_at=t0,
                ),
                AlertPendingItem(
                    id=uuid.uuid4(),
                    project_id=project.id,
                    destination_id=destination.id,
                    rule_id=rule.id,
                    scan_config_id=scan_a.id,
                    source_anomaly_id=owned_id,
                    scope_type=MetricScopeType.variable_value_drift.value,
                    scope_ref=str(owned_id),
                    scope_name="signup.plan",
                    bucket=t1,
                    direction="spike",
                    actual_count=1.0,
                    expected_count=0.0,
                    correlation_group_id=_incident_id(scan_a.id, rule.id, owned_id),
                ),
                AlertPendingItem(
                    id=uuid.uuid4(),
                    project_id=project.id,
                    destination_id=destination.id,
                    rule_id=rule.id,
                    scan_config_id=scan_b.id,
                    source_anomaly_id=owned_id,
                    scope_type=MetricScopeType.variable_value_drift.value,
                    scope_ref=str(owned_id),
                    scope_name="signup.plan",
                    bucket=t0,
                    direction="spike",
                    actual_count=1.0,
                    expected_count=0.0,
                    correlation_group_id=_incident_id(scan_b.id, rule.id, owned_id),
                ),
            ]
        )
        # The alert was paged and muted under scan A's incident.
        old_incident = _incident_id(scan_a.id, rule.id, owned_id)
        delivery = AlertDelivery(
            id=uuid.uuid4(),
            project_id=project.id,
            scan_config_id=scan_a.id,
            destination_id=destination.id,
            rule_id=rule.id,
            status="sent",
            channel="pagerduty",
            payload_snapshot={"pagerduty_dedup_keys": [f"tripl-{old_incident}"]},
        )
        session.add(delivery)
        session.flush()
        session.add_all(
            [
                AlertDeliveryItem(
                    id=uuid.uuid4(),
                    delivery_id=delivery.id,
                    scope_type=MetricScopeType.variable_value_drift.value,
                    scope_ref=str(owned_id),
                    scope_name="signup.plan",
                    bucket=t1,
                    direction="spike",
                    actual_count=1.0,
                    expected_count=0.0,
                    absolute_delta=1.0,
                    percent_delta=0.0,
                    correlation_group_id=old_incident,
                ),
                AlertCorrelationState(
                    id=uuid.uuid4(),
                    project_id=project.id,
                    correlation_group_id=old_incident,
                    status="muted",
                ),
            ]
        )
        session.commit()
        scan_a_id, scan_b_id = scan_a.id, scan_b.id
        new_incident = _incident_id(None, rule.id, owned_id)

    # Upgrade backfills variable_value_drift_scans, collapses states/pending items, drops column.
    with pg_engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()
    insp = sa.inspect(pg_engine)
    assert "variable_value_drift_scans" in insp.get_table_names()
    assert "scan_config_id" not in {
        col["name"] for col in insp.get_columns("variable_value_drifts")
    }
    indexes = {idx["name"] for idx in insp.get_indexes("variable_value_drift_scans")}
    assert "ix_variable_value_drift_scans_scan_config_id" in indexes

    with factory() as session:
        owners = session.execute(select(VariableValueDriftScan)).scalars().all()
        assert [
            (o.variable_value_drift_id, o.scan_config_id, o.observed_values) for o in owners
        ] == [(owned_id, scan_a_id, ["x"])]
        [state] = session.execute(select(AlertRuleState)).scalars().all()
        assert (state.scan_config_id, state.is_active) == (None, True)
        [pending] = session.execute(select(AlertPendingItem)).scalars().all()
        assert (pending.scan_config_id, pending.correlation_group_id) == (None, new_incident)
        decisions = {
            row.correlation_group_id: str(row.status)
            for row in session.scalars(select(AlertCorrelationState))
        }
        assert decisions == {new_incident: "muted", old_incident: "resolved"}
        [job] = session.scalars(select(WorkerJob)).all()
        assert job.args_json == [str(project.id), [str(old_incident)]]

        # Add a second, newer owner before testing downgrade picks the latest owner.
        session.add(
            VariableValueDriftScan(
                variable_value_drift_id=owned_id, scan_config_id=scan_b_id, last_seen_at=t1
            )
        )
        session.commit()

    # Downgrade restores scan_config_id with the latest owner (scan_b), NULL for unowned.
    with pg_engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
    with pg_engine.connect() as conn:
        restored = dict(
            conn.execute(text("SELECT id, scan_config_id FROM variable_value_drifts")).all()
        )
        assert restored == {owned_id: scan_b_id, unowned_id: None}
        assert conn.execute(text("SELECT count(*) FROM alert_rule_states")).scalar_one() == 0
        assert conn.execute(text("SELECT count(*) FROM alert_pending_items")).scalar_one() == 0

    # Re-upgrade succeeds cleanly with decisions already stored under the new id.
    with pg_engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()
    with factory() as session:
        owners = session.execute(select(VariableValueDriftScan)).scalars().all()
        assert [(o.variable_value_drift_id, o.scan_config_id) for o in owners] == [
            (owned_id, scan_b_id)
        ]
        decisions = {
            row.correlation_group_id: str(row.status)
            for row in session.scalars(select(AlertCorrelationState))
        }
        assert decisions == {new_incident: "muted", old_incident: "resolved"}


def test_variable_value_drift_scans_cascades_on_scan_and_drift_delete(
    pg_engine: sa.Engine,
) -> None:
    """Both foreign keys of variable_value_drift_scans carry ON DELETE CASCADE."""
    factory = sessionmaker(pg_engine, expire_on_commit=False)

    with factory() as session:
        project, scan_a, scan_b, var_a, var_b, event, _dest, _rule = _seed_parents(session)
        drift_a = VariableValueDrift(
            id=uuid.uuid4(),
            project_id=project.id,
            variable_id=var_a.id,
            event_id=event.id,
            observed_values=["x"],
        )
        drift_b = VariableValueDrift(
            id=uuid.uuid4(),
            project_id=project.id,
            variable_id=var_b.id,
            event_id=event.id,
            observed_values=["y"],
        )
        session.add_all([drift_a, drift_b])
        session.flush()
        session.add_all(
            [
                VariableValueDriftScan(
                    variable_value_drift_id=drift_a.id, scan_config_id=scan_a.id
                ),
                VariableValueDriftScan(
                    variable_value_drift_id=drift_a.id, scan_config_id=scan_b.id
                ),
                VariableValueDriftScan(
                    variable_value_drift_id=drift_b.id, scan_config_id=scan_b.id
                ),
            ]
        )
        session.commit()
        scan_a_id, scan_b_id, drift_a_id, drift_b_id = (
            scan_a.id,
            scan_b.id,
            drift_a.id,
            drift_b.id,
        )

    # Deleting scan_a cascades only scan_a's join row; drift_a keeps scan_b.
    with factory() as session:
        session.execute(delete(ScanConfig).where(ScanConfig.id == scan_a_id))
        session.commit()
    with factory() as session:
        rows = session.execute(select(VariableValueDriftScan)).scalars().all()
        assert {(r.variable_value_drift_id, r.scan_config_id) for r in rows} == {
            (drift_a_id, scan_b_id),
            (drift_b_id, scan_b_id),
        }

    # Deleting drift_b cascades its join row.
    with factory() as session:
        session.execute(delete(VariableValueDrift).where(VariableValueDrift.id == drift_b_id))
        session.commit()
    with factory() as session:
        rows = session.execute(select(VariableValueDriftScan)).scalars().all()
        assert [(r.variable_value_drift_id, r.scan_config_id) for r in rows] == [
            (drift_a_id, scan_b_id)
        ]
