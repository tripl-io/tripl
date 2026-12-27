"""PostgreSQL invariants for nullable ``alert_deliveries.scan_config_id``.

Verifies the real DDL/DML of revision ``d8a3f1e5b2c7`` (upgrade, NULL insert,
downgrade cleanup + NOT NULL restoration, re-upgrade) and ``ON DELETE CASCADE``
when a scan config is deleted beside NULL-scan deliveries.

Skipped when ``TRIPL_TEST_PG_URL`` is unset; fails when
``TRIPL_TEST_PG_REQUIRED=1`` cannot reach PostgreSQL (see
``test_alert_digest_concurrency_pg``).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import MetricScopeType
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.tests._pg_url import _engine_or_skip

pytestmark = pytest.mark.pg_concurrency

_REVISION_ID = "d8a3f1e5b2c7"


def _migration_module() -> Any:
    backend_root = Path(__file__).resolve().parents[3]
    config = Config(str(backend_root / "alembic.ini"))
    config.set_main_option("script_location", str(backend_root / "alembic"))
    script = ScriptDirectory.from_config(config)
    rev = script.get_revision(_REVISION_ID)
    assert rev is not None
    return rev.module


def _scan_config_id_nullable(engine: sa.Engine) -> bool:
    columns = {col["name"]: col for col in sa.inspect(engine).get_columns("alert_deliveries")}
    return bool(columns["scan_config_id"]["nullable"])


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


def _seed_parents(
    session: Session,
) -> tuple[Project, ScanConfig, AlertDestination, AlertRule]:
    project = Project(
        id=uuid.uuid4(),
        name="Null Scan PG",
        slug=f"null-scan-pg-{uuid.uuid4().hex[:8]}",
        description="",
        timezone="UTC",
    )
    data_source = DataSource(
        id=uuid.uuid4(),
        name=f"DS {uuid.uuid4().hex[:8]}",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    config = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=data_source.id,
        project_id=project.id,
        name="Hourly Scan",
        base_query="SELECT time, event_name FROM events",
        time_column="time",
        cardinality_threshold=100,
        interval="1h",
    )
    destination = AlertDestination(
        id=uuid.uuid4(),
        project_id=project.id,
        type="slack",
        name="Ops Slack",
        enabled=True,
        webhook_url_encrypted="secret",
    )
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name="Everything",
        enabled=True,
    )
    session.add_all([project, data_source])
    session.flush()
    session.add_all([config, destination])
    session.flush()
    session.add(rule)
    session.commit()
    return project, config, destination, rule


def _make_delivery(
    *,
    project_id: uuid.UUID,
    scan_config_id: uuid.UUID | None,
    destination_id: uuid.UUID,
    rule_id: uuid.UUID,
) -> AlertDelivery:
    return AlertDelivery(
        id=uuid.uuid4(),
        project_id=project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_id,
        status="sent",
        channel="slack",
        matched_count=1,
    )


def test_migration_allows_null_delivery_and_downgrade_removes_it(pg_engine: sa.Engine) -> None:
    """Upgrade, insert NULL delivery, downgrade drops it and restores NOT NULL, upgrade again."""
    migration = _migration_module()
    factory = sessionmaker(pg_engine, expire_on_commit=False)

    # Put the table into the parent revision's NOT NULL state first.
    with pg_engine.begin() as conn:
        conn.execute(text("ALTER TABLE alert_deliveries ALTER COLUMN scan_config_id SET NOT NULL"))
    assert _scan_config_id_nullable(pg_engine) is False

    # Upgrade allows NULL scan_config_id.
    with pg_engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()
    assert _scan_config_id_nullable(pg_engine) is True

    with factory() as session:
        project, config, destination, rule = _seed_parents(session)
        null_delivery = _make_delivery(
            project_id=project.id,
            scan_config_id=None,
            destination_id=destination.id,
            rule_id=rule.id,
        )
        scan_delivery = _make_delivery(
            project_id=project.id,
            scan_config_id=config.id,
            destination_id=destination.id,
            rule_id=rule.id,
        )
        session.add_all([null_delivery, scan_delivery])
        session.commit()
        null_id = null_delivery.id
        scan_id = scan_delivery.id
        project_id = project.id
        destination_id = destination.id
        rule_id = rule.id

    # Downgrade removes NULL deliveries, keeps scan-backed ones, and restores NOT NULL.
    with pg_engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
    assert _scan_config_id_nullable(pg_engine) is False

    with factory() as session:
        remaining = session.scalars(select(AlertDelivery.id)).all()
        assert remaining == [scan_id]
        assert null_id not in remaining

        session.add(
            _make_delivery(
                project_id=project_id,
                scan_config_id=None,
                destination_id=destination_id,
                rule_id=rule_id,
            )
        )
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()

    # Re-upgrade restores nullability and accepts NULL deliveries again.
    with pg_engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()
    assert _scan_config_id_nullable(pg_engine) is True

    with factory() as session:
        after_reupgrade = _make_delivery(
            project_id=project_id,
            scan_config_id=None,
            destination_id=destination_id,
            rule_id=rule_id,
        )
        session.add(after_reupgrade)
        session.commit()
        assert session.get(AlertDelivery, after_reupgrade.id) is not None


def test_deleting_scan_cascades_its_deliveries_and_keeps_null_ones(pg_engine: sa.Engine) -> None:
    """Deleting a ScanConfig cascades its deliveries and leaves NULL-scan deliveries intact."""
    factory = sessionmaker(pg_engine, expire_on_commit=False)

    with factory() as session:
        project, config, destination, rule = _seed_parents(session)
        scan_delivery = _make_delivery(
            project_id=project.id,
            scan_config_id=config.id,
            destination_id=destination.id,
            rule_id=rule.id,
        )
        null_delivery = _make_delivery(
            project_id=project.id,
            scan_config_id=None,
            destination_id=destination.id,
            rule_id=rule.id,
        )
        session.add_all([scan_delivery, null_delivery])
        session.flush()
        now = datetime.now(UTC)
        for delivery, scope_type in (
            (scan_delivery, MetricScopeType.project_total.value),
            (null_delivery, MetricScopeType.metric.value),
        ):
            session.add(
                AlertDeliveryItem(
                    id=uuid.uuid4(),
                    delivery_id=delivery.id,
                    scope_type=scope_type,
                    scope_ref=str(uuid.uuid4()),
                    scope_name="Scope",
                    bucket=now,
                    direction="spike",
                    actual_count=100.0,
                    expected_count=10.0,
                    absolute_delta=90.0,
                    percent_delta=900.0,
                )
            )
        session.commit()
        config_id = config.id
        null_delivery_id = null_delivery.id

    with factory() as session:
        session.execute(delete(ScanConfig).where(ScanConfig.id == config_id))
        session.commit()

    with factory() as session:
        deliveries = session.scalars(select(AlertDelivery)).all()
        assert [row.id for row in deliveries] == [null_delivery_id]
        assert deliveries[0].scan_config_id is None
        items = session.scalars(select(AlertDeliveryItem)).all()
        assert [row.delivery_id for row in items] == [null_delivery_id]
