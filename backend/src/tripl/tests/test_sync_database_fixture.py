"""The shared sync database: enforcing, isolated, and reset only when used."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.organization import DEFAULT_ORG_ID, Organization
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.tests import conftest
from tripl.tests._sqlite import add_parents_first


def _delivery_graph() -> list[Base]:
    """An alert delivery and every row it references, children first."""
    project = Project(id=uuid.uuid4(), name="Graph", slug="graph", description="")
    source = DataSource(
        id=uuid.uuid4(),
        name="warehouse",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    scan = ScanConfig(
        id=uuid.uuid4(),
        project_id=project.id,
        data_source_id=source.id,
        name="scan",
        base_query="SELECT 1",
    )
    destination = AlertDestination(
        id=uuid.uuid4(), project_id=project.id, type="slack", name="Slack", enabled=True
    )
    rule = AlertRule(id=uuid.uuid4(), destination_id=destination.id, name="Rule", enabled=True)
    delivery = AlertDelivery(
        id=uuid.uuid4(),
        project_id=project.id,
        scan_config_id=scan.id,
        destination_id=destination.id,
        rule_id=rule.id,
        channel="slack",
        status="pending",
        matched_count=1,
        payload_snapshot={},
    )
    return [delivery, rule, destination, scan, source, project]


@pytest.mark.parametrize("missing", range(1, 6))
def test_a_row_without_its_parent_is_refused(sync_session: Session, missing: int) -> None:
    rows = _delivery_graph()
    del rows[missing]
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        add_parents_first(sync_session, rows)


@pytest.mark.parametrize("backwards", [False, True])
def test_a_whole_graph_is_added_in_any_order(sync_session: Session, backwards: bool) -> None:
    rows = _delivery_graph()
    add_parents_first(sync_session, reversed(rows) if backwards else rows)
    sync_session.commit()
    assert sync_session.scalar(sa.select(sa.func.count()).select_from(AlertDelivery)) == 1


def test_a_deleted_parent_takes_its_children_with_it(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        add_parents_first(session, _delivery_graph())
        session.commit()
        session.execute(sa.delete(Project))
        session.commit()
    with sync_session_factory() as session:
        assert session.scalars(sa.select(AlertDelivery)).all() == []


@pytest.mark.parametrize("run", [1, 2])
def test_every_test_starts_from_the_empty_full_schema(
    sync_engine: Engine, sync_session: Session, run: int
) -> None:
    assert set(sa.inspect(sync_engine).get_table_names()) >= set(Base.metadata.tables)
    assert sync_session.scalars(sa.select(Organization.id)).all() == [DEFAULT_ORG_ID]
    assert sync_session.scalars(sa.select(Project)).all() == []
    sync_session.add(Project(name=f"Run {run}", slug="same-slug", description=""))
    sync_session.commit()


def test_the_copy_is_the_tests_own(sync_db_path: Path, _sync_db_template: Path) -> None:
    assert sync_db_path != _sync_db_template


def test_a_test_that_never_opens_the_shared_database_does_not_mark_it() -> None:
    assert conftest._shared_db_used is False


async def test_opening_the_shared_database_marks_it_for_a_reset() -> None:
    async with conftest.TestSessionLocal() as session:
        await session.execute(sa.select(Project))
    assert conftest._shared_db_used is True
