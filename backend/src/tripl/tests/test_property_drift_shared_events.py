"""Two scan configs that feed one event share ownership of a property drift.

Each scan that observes a drift records itself in ``property_drift_scans``. A
scan that stops seeing it drops only its own ownership; the drift row (and its
single project-global alert incident) stay open while any other scan still owns
it, and clear only once the last owner stops seeing it or is deleted. Unowned
rows (no join rows) keep their meaning: any scan that checks the target adopts
or clears them.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import insert, select, update
from sqlalchemy.orm import Session, sessionmaker

import tripl.worker.app  # noqa: F401  (import-order side effect, see test_property_drift_alerts)
from tripl.alerting_matching import SCOPE_PROPERTY_DRIFT
from tripl.core import property_drift
from tripl.core.analyzers._event_generator_merge import _move_property_drifts
from tripl.core.analyzers._event_generator_variables import ContextFacts
from tripl.core.property_drift import (
    TYPE_CHANGE_CLEAR_GRACE,
    detect_event_property_drifts,
    settle_type_findings,
    type_findings,
)
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_state import AlertRuleState
from tripl.models.data_source import DataSource
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.project import Project
from tripl.models.property_drift import PropertyDrift, PropertyDriftScan
from tripl.models.scan_config import ScanConfig
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.services.alerting.candidates import load_property_drift_candidates
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.tasks import alerts as alerts_task
from tripl.worker.tasks.metrics import dispatch as metrics_dispatch
from tripl.worker.tasks.metrics.signals import live_candidate_rows
from tripl.worker.tasks.notification_producers import _property_drift_drafts

T0 = datetime(2026, 12, 1, tzinfo=UTC)
KINDS = ["missing_required", "new_property", "type_change"]


def _presence(rate: float) -> ContextFacts:
    return ContextFacts(
        source_column="", value_kind="high", observed_count=0, values=[], presence_rate=rate
    )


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
                (self.listed.id, self.event.id, uuid.uuid4()): _presence(0.5 if missing else 1.0)
            }
            if found and kind == "new_property":
                contexts[(self.unlisted.id, self.event.id, uuid.uuid4())] = _presence(0.4)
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

    def owners_of(self, drift_id: uuid.UUID) -> set[uuid.UUID]:
        return set(
            self.session.execute(
                select(PropertyDriftScan.scan_config_id).where(
                    PropertyDriftScan.property_drift_id == drift_id
                )
            ).scalars()
        )


def _seed_world(session: Session) -> _World:
    project = Project(
        id=uuid.uuid4(),
        name="Shared",
        slug=f"shared-{uuid.uuid4().hex[:6]}",
        description="",
    )
    source = DataSource(
        id=uuid.uuid4(),
        name=f"wh-{uuid.uuid4().hex[:6]}",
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
            time_column="time",
            interval="1h",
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
    return _World(session, listed, unlisted, event, scan_a, scan_b)


@pytest.fixture
def world(sync_session: Session) -> _World:
    return _seed_world(sync_session)


# Past the grace a type change waits out, so an agreeing scan may clear it.
_LATER = T0 + TYPE_CHANGE_CLEAR_GRACE + timedelta(days=1)


@pytest.mark.parametrize("kind", KINDS)
def test_a_scan_that_does_not_find_it_leaves_another_scans_row(world: _World, kind: str) -> None:
    world.run(world.scan_a, kind, found=True)
    [opened] = world.rows()
    opened_id = opened.id

    world.run(world.scan_b, kind, found=False, at=_LATER)

    [row] = world.rows()
    assert (row.id, row.kind) == (opened_id, kind)
    assert world.owners_of(row.id) == {world.scan_a.id}

    world.run(world.scan_a, kind, found=False, at=_LATER)
    assert world.rows() == []


@pytest.mark.parametrize("kind", KINDS)
def test_each_scan_that_finds_it_records_ownership_on_the_same_row(
    world: _World, kind: str
) -> None:
    ids = set()
    for scan in (world.scan_a, world.scan_b, world.scan_a, world.scan_b):
        # Now, not T0: the readers only take drifts inside the retention window.
        world.run(scan, kind, found=True, at=datetime.now(UTC))
        [row] = world.rows()
        ids.add(row.id)
        candidates = load_property_drift_candidates(
            world.session, live_candidate_rows(world.session, scan)
        )
        assert [candidate.id for candidate in candidates] == [row.id]
        # A type change names no event, so it has no watchers to notify.
        drafts = _property_drift_drafts(world.session, scan)
        assert [draft.entity_id for draft in drafts] == (
            [] if kind == "type_change" else [world.event.id]
        )
    assert len(ids) == 1
    [row] = world.rows()
    assert world.owners_of(row.id) == {world.scan_a.id, world.scan_b.id}


@pytest.mark.parametrize("kind", KINDS)
def test_an_unowned_row_goes_to_the_next_scan_that_finds_it(world: _World, kind: str) -> None:
    """A row with no scan-ownership entries is adopted by the next scan that finds it."""
    world.run(world.scan_a, kind, found=True)
    [opened] = world.rows()
    opened_id = opened.id
    opened.scans.clear()
    world.session.commit()
    assert world.owners_of(opened_id) == set()

    world.run(world.scan_b, kind, found=True)

    [row] = world.rows()
    assert row.id == opened_id
    assert world.owners_of(row.id) == {world.scan_b.id}


@pytest.mark.parametrize("kind", KINDS)
def test_an_unowned_row_is_cleared_by_any_scan_that_measures_it(world: _World, kind: str) -> None:
    """A row with no scan-ownership entries is cleared by any scan that no longer sees it."""
    world.run(world.scan_a, kind, found=True)
    [opened] = world.rows()
    opened.scans.clear()
    world.session.commit()

    world.run(world.scan_b, kind, found=False, at=_LATER)

    assert world.rows() == []


@pytest.mark.parametrize("kind", KINDS)
def test_two_scans_owning_one_drift_keep_row_when_only_one_stops_seeing_it(
    world: _World, kind: str
) -> None:
    """Stopping in scan B removes only scan B's ownership; scan A keeps the row."""
    world.run(world.scan_a, kind, found=True, at=T0)
    world.run(world.scan_b, kind, found=True, at=T0)
    [opened] = world.rows()
    opened_id = opened.id
    assert world.owners_of(opened_id) == {world.scan_a.id, world.scan_b.id}

    world.run(world.scan_b, kind, found=False, at=_LATER)

    [still_open] = world.rows()
    assert still_open.id == opened_id
    assert world.owners_of(opened_id) == {world.scan_a.id}

    world.run(world.scan_a, kind, found=False, at=_LATER)
    assert world.rows() == []


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("lapsed_by", ["no schedule", "no time column", "not seen for weeks"])
def test_an_owner_that_no_longer_watches_does_not_keep_a_fixed_drift(
    world: _World, kind: str, lapsed_by: str
) -> None:
    now = datetime.now(UTC)
    seen_at = now - TYPE_CHANGE_CLEAR_GRACE - timedelta(days=1)
    world.run(world.scan_a, kind, found=True)
    world.run(world.scan_b, kind, found=True)
    world.session.execute(update(PropertyDriftScan).values(last_seen_at=seen_at))
    if lapsed_by == "no schedule":
        world.scan_b.interval = None
    elif lapsed_by == "no time column":
        world.scan_b.time_column = None
    else:
        world.session.execute(
            update(PropertyDriftScan)
            .where(PropertyDriftScan.scan_config_id == world.scan_b.id)
            .values(last_seen_at=now - timedelta(days=15))
        )
    world.session.commit()
    world.session.expire_all()

    world.run(world.scan_a, kind, found=False, at=now)

    assert world.rows() == []


def test_type_change_grace_is_tracked_per_owning_scan(world: _World) -> None:
    """Scan A's grace expires against its own last_seen_at even when scan B disagreed later."""
    world.run(world.scan_a, "type_change", found=True, at=T0)
    world.run(world.scan_b, "type_change", found=True, at=T0 + timedelta(days=5))
    [row] = world.rows()
    drift_id = row.id

    # 8 days after T0: past scan A's grace, within scan B's grace.
    world.run(world.scan_a, "type_change", found=False, at=T0 + timedelta(days=8))
    assert world.owners_of(drift_id) == {world.scan_b.id}

    # 9 days after T0: still only 4 days after scan B last disagreed.
    world.run(world.scan_b, "type_change", found=False, at=T0 + timedelta(days=9))
    assert world.owners_of(drift_id) == {world.scan_b.id}

    # 13 days after T0: past scan B's grace and last owner -> row clears.
    world.run(world.scan_b, "type_change", found=False, at=T0 + timedelta(days=13))
    assert world.rows() == []


def test_a_new_type_change_adopts_a_row_another_scan_inserts_meanwhile(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two first detections at once share one row instead of failing one of the runs."""
    other_id = uuid.uuid4()
    real_upsert = property_drift.upsert

    def upsert_after_other_scan(session: Session, model: type, *args: Any, **kwargs: Any) -> None:
        if model is PropertyDrift:
            session.execute(
                insert(PropertyDrift).values(
                    id=other_id,
                    project_id=world.scan_a.project_id,
                    variable_id=world.listed.id,
                    kind="type_change",
                    detail={
                        "observed_type": "boolean",
                        "observed_types": ["boolean"],
                        "scans_checked": 1,
                        "scans_disagreed": 1,
                    },
                )
            )
        real_upsert(session, model, *args, **kwargs)

    monkeypatch.setattr(property_drift, "upsert", upsert_after_other_scan)
    world.run(world.scan_b, "type_change", found=True)

    [row] = world.rows()
    assert (row.id, row.detail["scans_disagreed"]) == (other_id, 2)
    assert row.detail["observed_types"] == ["boolean", "string"]
    assert world.owners_of(row.id) == {world.scan_b.id}


def _dispatch_and_mark_sent(
    factory: sessionmaker[Session], config_id: uuid.UUID
) -> list[uuid.UUID]:
    with factory() as session:
        config = session.get(ScanConfig, config_id)
        assert config is not None
        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.commit()
    with factory() as session:
        for delivery_id in delivery_ids:
            delivery = session.get(AlertDelivery, delivery_id)
            assert delivery is not None
            delivery.sent_at = datetime.now(UTC)
            alerts_task._stamp_rule_state(session, delivery)
        session.commit()
    return delivery_ids


def test_two_scans_send_one_alert_per_drift_and_keep_state_open_while_one_owns_it(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """One project-wide alert per drift across scans; scan-bound rules track their own scan."""
    now = datetime.now(UTC)
    with sync_session_factory() as session:
        world = _seed_world(session)
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=world.scan_a.project_id,
            type="slack",
            name="Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        session.add(destination)
        session.flush()
        project_rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            name="All scans",
            enabled=True,
            include_project_total=False,
            include_event_types=False,
            include_events=False,
            include_property_drifts=True,
            cooldown_minutes=1440,
        )
        ios_rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            scan_config_id=world.scan_a.id,
            name="iOS only",
            enabled=True,
            include_project_total=False,
            include_event_types=False,
            include_events=False,
            include_property_drifts=True,
            cooldown_minutes=1440,
        )
        android_rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            scan_config_id=world.scan_b.id,
            name="Android only",
            enabled=True,
            include_project_total=False,
            include_event_types=False,
            include_events=False,
            include_property_drifts=True,
            cooldown_minutes=1440,
        )
        session.add_all([project_rule, ios_rule, android_rule])
        session.commit()

        world.run(world.scan_a, "missing_required", found=True, at=now)
        world.run(world.scan_b, "missing_required", found=True, at=now)
        [drift] = world.rows()
        drift_id = drift.id
        scan_a_id = world.scan_a.id
        scan_b_id = world.scan_b.id
        project_rule_id = project_rule.id
        ios_rule_id = ios_rule.id
        android_rule_id = android_rule.id
        listed_id = world.listed.id
        event_id = world.event.id

    # Both scans dispatch: each matching rule sends exactly once for the drift.
    _dispatch_and_mark_sent(sync_session_factory, scan_a_id)
    _dispatch_and_mark_sent(sync_session_factory, scan_b_id)

    with sync_session_factory() as session:
        items = list(
            session.execute(
                select(AlertDeliveryItem, AlertDelivery.rule_id)
                .join(AlertDelivery, AlertDelivery.id == AlertDeliveryItem.delivery_id)
                .where(AlertDeliveryItem.scope_type == SCOPE_PROPERTY_DRIFT)
            ).all()
        )
        counts_by_rule: dict[uuid.UUID, int] = {}
        for item, rule_id in items:
            assert item.scope_ref == str(drift_id)
            counts_by_rule[rule_id] = counts_by_rule.get(rule_id, 0) + 1
        assert counts_by_rule == {project_rule_id: 1, ios_rule_id: 1, android_rule_id: 1}

    # Scan B stops seeing the drift; scan A still owns it.
    with sync_session_factory() as session:
        scan_b = session.get(ScanConfig, scan_b_id)
        assert scan_b is not None
        detect_event_property_drifts(
            session,
            project_id=scan_b.project_id,
            branch_id=None,
            scan_config_id=scan_b.id,
            contexts={(listed_id, event_id, uuid.uuid4()): _presence(1.0)},
            measured_events={event_id},
            json_columns={"payload"},
        )
        session.commit()

    _dispatch_and_mark_sent(sync_session_factory, scan_b_id)

    with sync_session_factory() as session:
        states = {
            state.rule_id: state.is_active
            for state in session.execute(
                select(AlertRuleState).where(
                    AlertRuleState.scope_type == SCOPE_PROPERTY_DRIFT,
                    AlertRuleState.scope_ref == str(drift_id),
                )
            ).scalars()
        }
        # Project-wide and iOS rules stay open; Android-bound rule closes.
        assert states == {project_rule_id: True, ios_rule_id: True, android_rule_id: False}

    # Scan A stops seeing the drift too -> drift clears and remaining rules close.
    with sync_session_factory() as session:
        scan_a = session.get(ScanConfig, scan_a_id)
        assert scan_a is not None
        detect_event_property_drifts(
            session,
            project_id=scan_a.project_id,
            branch_id=None,
            scan_config_id=scan_a.id,
            contexts={(listed_id, event_id, uuid.uuid4()): _presence(1.0)},
            measured_events={event_id},
            json_columns={"payload"},
        )
        session.commit()

    _dispatch_and_mark_sent(sync_session_factory, scan_a_id)

    with sync_session_factory() as session:
        assert session.execute(select(PropertyDrift)).scalars().all() == []
        states = {
            state.rule_id: state.is_active
            for state in session.execute(
                select(AlertRuleState).where(
                    AlertRuleState.scope_type == SCOPE_PROPERTY_DRIFT,
                    AlertRuleState.scope_ref == str(drift_id),
                )
            ).scalars()
        }
        assert states == {project_rule_id: False, ios_rule_id: False, android_rule_id: False}


def test_event_merge_absorbs_source_drift_scan_ownership(world: _World) -> None:
    """When two events with the same drift merge, the surviving row keeps both owners."""
    source_event = Event(
        id=uuid.uuid4(),
        project_id=world.event.project_id,
        event_type_id=world.event.event_type_id,
        name="signup_v1",
    )
    world.session.add(source_event)
    world.session.flush()
    target_drift = PropertyDrift(
        id=uuid.uuid4(),
        project_id=world.event.project_id,
        variable_id=world.listed.id,
        event_id=world.event.id,
        kind="missing_required",
        detail={"presence_rate": 0.4, "threshold": 0.95},
    )
    source_drift = PropertyDrift(
        id=uuid.uuid4(),
        project_id=world.event.project_id,
        variable_id=world.listed.id,
        event_id=source_event.id,
        kind="missing_required",
        detail={"presence_rate": 0.5, "threshold": 0.95},
    )
    world.session.add_all([target_drift, source_drift])
    world.session.flush()
    world.session.add_all(
        [
            PropertyDriftScan(
                property_drift_id=target_drift.id,
                scan_config_id=world.scan_a.id,
                last_seen_at=T0,
            ),
            PropertyDriftScan(
                property_drift_id=source_drift.id,
                scan_config_id=world.scan_b.id,
                last_seen_at=T0,
            ),
        ]
    )
    world.session.commit()

    _move_property_drifts(world.session, source=source_event, target=world.event)
    world.session.commit()
    world.session.expire_all()

    [remaining] = world.rows()
    assert remaining.id == target_drift.id
    assert world.owners_of(remaining.id) == {world.scan_a.id, world.scan_b.id}


@pytest.mark.asyncio
async def test_deleting_a_scan_removes_only_drifts_with_no_other_owner(
    client: AsyncClient,
) -> None:
    """Deleting a scan drops solo untriaged drifts; shared, triaged, and unowned stay."""
    slug = f"pd-del-{uuid.uuid4().hex[:6]}"
    proj = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert proj.status_code == 201, proj.text
    project_id = uuid.UUID(proj.json()["id"])

    async with TestSessionLocal() as session:
        ds = DataSource(
            id=uuid.uuid4(),
            name=f"wh-{uuid.uuid4().hex[:6]}",
            db_type="clickhouse",
            host="localhost",
            port=9000,
            database_name="db",
            username="u",
            password_encrypted="",
        )
        et = EventType(id=uuid.uuid4(), project_id=project_id, name="track", display_name="Track")
        session.add_all([ds, et])
        await session.flush()
        scan_a = ScanConfig(
            id=uuid.uuid4(),
            project_id=project_id,
            data_source_id=ds.id,
            name="ios",
            base_query="SELECT 1",
        )
        scan_b = ScanConfig(
            id=uuid.uuid4(),
            project_id=project_id,
            data_source_id=ds.id,
            name="android",
            base_query="SELECT 1",
        )
        v_shared, v_solo, v_triaged, v_unowned = (
            Variable(id=uuid.uuid4(), project_id=project_id, name=name, description="")
            for name in ("shared_p", "solo_p", "triaged_p", "unowned_p")
        )
        event = Event(id=uuid.uuid4(), project_id=project_id, event_type_id=et.id, name="signup")
        session.add_all([scan_a, scan_b, v_shared, v_solo, v_triaged, v_unowned, event])
        await session.flush()

        shared = PropertyDrift(
            id=uuid.uuid4(),
            project_id=project_id,
            variable_id=v_shared.id,
            event_id=event.id,
            kind="missing_required",
        )
        solo = PropertyDrift(
            id=uuid.uuid4(),
            project_id=project_id,
            variable_id=v_solo.id,
            event_id=event.id,
            kind="missing_required",
        )
        triaged = PropertyDrift(
            id=uuid.uuid4(),
            project_id=project_id,
            variable_id=v_triaged.id,
            event_id=event.id,
            kind="missing_required",
            status="false_positive",
        )
        unowned = PropertyDrift(
            id=uuid.uuid4(),
            project_id=project_id,
            variable_id=v_unowned.id,
            event_id=event.id,
            kind="missing_required",
        )
        session.add_all([shared, solo, triaged, unowned])
        await session.flush()
        session.add_all(
            [
                PropertyDriftScan(property_drift_id=shared.id, scan_config_id=scan_a.id),
                PropertyDriftScan(property_drift_id=shared.id, scan_config_id=scan_b.id),
                PropertyDriftScan(property_drift_id=solo.id, scan_config_id=scan_a.id),
                PropertyDriftScan(property_drift_id=triaged.id, scan_config_id=scan_a.id),
            ]
        )
        await session.commit()
        scan_a_id, scan_b_id = scan_a.id, scan_b.id
        shared_id, solo_id, triaged_id, unowned_id = shared.id, solo.id, triaged.id, unowned.id

    resp = await client.delete(f"/api/v1/projects/{slug}/scans/{scan_a_id}")
    assert resp.status_code == 204, resp.text

    listed = await client.get(f"/api/v1/projects/{slug}/properties/property-drifts")
    assert listed.status_code == 200, listed.text
    by_id = {uuid.UUID(item["id"]): item for item in listed.json()["items"]}
    assert solo_id not in by_id
    assert set(by_id) == {shared_id, triaged_id, unowned_id}
    assert by_id[shared_id]["scan_config_ids"] == [str(scan_b_id)]
    assert by_id[triaged_id]["scan_config_ids"] == []
    assert by_id[unowned_id]["scan_config_ids"] == []

    # Deleting scan B now deletes the previously shared drift too.
    resp2 = await client.delete(f"/api/v1/projects/{slug}/scans/{scan_b_id}")
    assert resp2.status_code == 204, resp2.text

    listed2 = await client.get(f"/api/v1/projects/{slug}/properties/property-drifts")
    assert {uuid.UUID(item["id"]) for item in listed2.json()["items"]} == {triaged_id, unowned_id}


@pytest.mark.asyncio
async def test_deleting_a_data_source_removes_drifts_all_its_scans_own(
    client: AsyncClient,
) -> None:
    """A drift two doomed scans share goes; one a scan of another source sees stays."""

    def seed(session: Session) -> tuple[uuid.UUID, uuid.UUID]:
        world = _seed_world(session)
        other_source = DataSource(
            id=uuid.uuid4(),
            name=f"wh-{uuid.uuid4().hex[:6]}",
            db_type="clickhouse",
            host="localhost",
            port=9000,
            database_name="db",
            username="u",
        )
        session.add(other_source)
        session.flush()
        other_scan = ScanConfig(
            id=uuid.uuid4(),
            project_id=world.event.project_id,
            data_source_id=other_source.id,
            name="web",
            base_query="SELECT 1",
        )
        session.add(other_scan)
        world.run(world.scan_a, "missing_required", found=True)
        world.run(world.scan_b, "missing_required", found=True)
        world.run(world.scan_a, "type_change", found=True)
        world.run(other_scan, "type_change", found=True)
        return world.scan_a.data_source_id, other_scan.id

    async with TestSessionLocal() as session:
        source_id, other_scan_id = await session.run_sync(seed)

    resp = await client.delete(f"/api/v1/data-sources/{source_id}")
    assert resp.status_code == 204, resp.text

    async with TestSessionLocal() as session:
        [left] = (await session.scalars(select(PropertyDrift))).all()
        assert (left.kind, left.scan_config_ids) == ("type_change", [other_scan_id])
