"""Two scan configs that feed one event do not undo each other's property drifts.

A row belongs to the config that last found it, so that config's collection can
alert on it. A config that does not find it leaves another config's row alone.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

import tripl.worker.app  # noqa: F401  (import-order side effect, see test_property_drift_alerts)
from tripl.core.property_drift import (
    TYPE_CHANGE_CLEAR_GRACE,
    detect_event_property_drifts,
    settle_type_findings,
    type_findings,
)
from tripl.models import Base
from tripl.models.data_source import DataSource
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.project import Project
from tripl.models.property_drift import PropertyDrift
from tripl.models.scan_config import ScanConfig
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.tests._sqlite import enable_sqlite_foreign_keys
from tripl.worker.tasks.metrics.signals import _get_active_property_drift_candidates
from tripl.worker.tasks.notification_producers import _property_drift_drafts

T0 = datetime(2026, 12, 1, tzinfo=UTC)
KINDS = ["missing_required", "new_property", "type_change"]


@dataclass
class _World:
    session: Session
    listed: Variable  # required on the event's property list
    unlisted: Variable  # not on it
    event: Event
    scan_a: ScanConfig
    scan_b: ScanConfig

    def run(self, scan: ScanConfig, kind: str, *, found: bool, at: datetime = T0) -> None:
        """One run of ``scan`` that measures the event and finds ``kind``, or does not."""
        if kind == "type_change":
            settle_type_findings(
                self.session,
                project_id=scan.project_id,
                scan_config_id=scan.id,
                findings=type_findings(
                    [self.listed], {"payload.seats": ("string" if found else "number", None)}
                ),
                checked={self.listed.id},
                now=at,
            )
        else:
            missing = found and kind == "missing_required"
            contexts = {
                (self.listed.id, self.event.id, uuid.uuid4()): {
                    "presence_rate": 0.5 if missing else 1.0
                }
            }
            if found and kind == "new_property":
                contexts[(self.unlisted.id, self.event.id, uuid.uuid4())] = {"presence_rate": 0.4}
            detect_event_property_drifts(
                self.session,
                project_id=scan.project_id,
                branch_id=None,
                scan_config_id=scan.id,
                contexts=contexts,
                measured_events={self.event.id},
                json_columns={"payload"},
            )
        self.session.commit()
        self.session.expire_all()

    def rows(self) -> list[PropertyDrift]:
        return list(self.session.execute(select(PropertyDrift)).scalars())


@pytest.fixture
def world() -> Iterator[_World]:
    engine = create_engine("sqlite:///:memory:")
    enable_sqlite_foreign_keys(engine)
    Base.metadata.create_all(engine)
    with sessionmaker(engine, expire_on_commit=False)() as session:
        project = Project(id=uuid.uuid4(), name="Shared", slug="shared", description="")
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
        event_type = EventType(
            id=uuid.uuid4(), project_id=project.id, name="track", display_name="Track"
        )
        scan_a, scan_b = (
            ScanConfig(
                id=uuid.uuid4(),
                project_id=project.id,
                data_source_id=source.id,
                name=name,
                base_query="SELECT 1",
            )
            for name in ("ios", "android")
        )
        listed, unlisted = (
            Variable(
                id=uuid.uuid4(),
                project_id=project.id,
                name=name,
                source_name=f"payload.{name}",
                variable_type="number",
                description="Typed by hand",
                bindings=[f"payload.{name}"],
                excluded_from_scans=False,
            )
            for name in ("seats", "plan")
        )
        session.add_all([event_type, scan_a, scan_b, listed, unlisted])
        session.flush()
        event = Event(
            id=uuid.uuid4(), project_id=project.id, event_type_id=event_type.id, name="signup"
        )
        session.add(event)
        session.flush()
        session.add(
            VariableEventValueOverride(
                project_id=project.id,
                branch_id=listed.branch_id,
                variable_id=listed.id,
                event_id=event.id,
                required=True,
            )
        )
        session.commit()
        yield _World(session, listed, unlisted, event, scan_a, scan_b)
    engine.dispose()


# Past the grace a type change waits out, so an agreeing scan may clear it.
_LATER = T0 + TYPE_CHANGE_CLEAR_GRACE + timedelta(days=1)


@pytest.mark.parametrize("kind", KINDS)
def test_a_scan_that_does_not_find_it_leaves_another_scans_row(world: _World, kind: str) -> None:
    world.run(world.scan_a, kind, found=True)
    [opened] = world.rows()
    opened_id = opened.id

    world.run(world.scan_b, kind, found=False, at=_LATER)

    [row] = world.rows()
    assert (row.id, row.kind, row.scan_config_id) == (opened_id, kind, world.scan_a.id)

    world.run(world.scan_a, kind, found=False, at=_LATER)
    assert world.rows() == []


@pytest.mark.parametrize("kind", KINDS)
def test_each_scan_that_finds_it_can_alert_on_the_same_row(world: _World, kind: str) -> None:
    ids = set()
    for scan in (world.scan_a, world.scan_b, world.scan_a, world.scan_b):
        # Now, not T0: the readers only take drifts inside the retention window.
        world.run(scan, kind, found=True, at=datetime.now(UTC))
        [row] = world.rows()
        ids.add(row.id)
        candidates = _get_active_property_drift_candidates(world.session, scan)
        assert [candidate.id for candidate in candidates.values()] == [row.id]
        # A type change names no event, so it has no watchers to notify.
        drafts = _property_drift_drafts(world.session, scan)
        assert [draft.entity_id for draft in drafts] == (
            [] if kind == "type_change" else [world.event.id]
        )
    assert len(ids) == 1


@pytest.mark.parametrize("kind", KINDS)
def test_a_row_whose_scan_was_deleted_goes_to_the_next_scan_that_finds_it(
    world: _World, kind: str
) -> None:
    world.run(world.scan_a, kind, found=True)
    [opened] = world.rows()
    opened_id = opened.id
    opened.scan_config_id = None  # what ON DELETE SET NULL leaves
    world.session.commit()

    world.run(world.scan_b, kind, found=True)

    [row] = world.rows()
    assert (row.id, row.scan_config_id) == (opened_id, world.scan_b.id)


@pytest.mark.parametrize("kind", KINDS)
def test_a_row_whose_scan_was_deleted_is_cleared_by_any_scan_that_measures_it(
    world: _World, kind: str
) -> None:
    world.run(world.scan_a, kind, found=True)
    [opened] = world.rows()
    opened.scan_config_id = None  # what ON DELETE SET NULL leaves
    world.session.commit()

    world.run(world.scan_b, kind, found=False, at=_LATER)

    assert world.rows() == []
