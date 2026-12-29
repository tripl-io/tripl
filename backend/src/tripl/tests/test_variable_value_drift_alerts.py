"""Alert-rule integration for variable value drifts."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import insert, select
from sqlalchemy.orm import Session, sessionmaker

import tripl.worker.app  # noqa: F401  (import-order side effect, see test_property_drift_alerts)
from tripl.alerting_matching import (
    SCOPE_VARIABLE_VALUE_DRIFT,
    DriftAlertCandidate,
    rule_matches_anomaly,
)
from tripl.core.adapters.base import ColumnInfo
from tripl.core.analyzers import _variable_value_drift
from tripl.core.analyzers._event_generator_merge import _move_variable_value_drifts
from tripl.core.analyzers._event_generator_variables import ContextFacts
from tripl.core.analyzers._variable_value_drift import detect_variable_value_drifts
from tripl.core.analyzers.cardinality import BreakdownAnalysis, CardinalityResult
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_pending_item import AlertPendingItem
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_state import AlertRuleState
from tripl.models.data_source import DataSource
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.variable import Variable
from tripl.models.variable_value_drift import VariableValueDrift, VariableValueDriftScan
from tripl.services.alerting.candidates import load_variable_value_drift_candidates
from tripl.tests._alert_digests import _run_flush
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.tasks import alerts as alerts_task
from tripl.worker.tasks.metrics import catalog_sync as metrics_catalog_sync
from tripl.worker.tasks.metrics import dispatch as metrics_dispatch
from tripl.worker.tasks.metrics.signals import live_candidate_rows


def _build_rule(**overrides: object) -> AlertRule:
    defaults: dict[str, object] = {
        "id": uuid.uuid4(),
        "destination_id": uuid.uuid4(),
        "name": "Value drift rule",
        "enabled": True,
        "include_project_total": True,
        "include_event_types": True,
        "include_events": True,
        "include_schema_drifts": False,
        "include_distribution_drifts": False,
        "include_release_regressions": False,
        "notify_on_spike": True,
        "notify_on_drop": True,
        "min_percent_delta": 0.0,
        "min_absolute_delta": 0,
        "min_expected_count": 0,
        "cooldown_minutes": 60,
        "message_template": None,
        "items_template": None,
        "message_format": "plain",
    }
    defaults.update(overrides)
    rule = AlertRule(**defaults)
    rule.filters = []
    return rule


def _candidate() -> DriftAlertCandidate:
    return DriftAlertCandidate(
        id=uuid.uuid4(),
        scan_config_id=uuid.uuid4(),
        scope_type=SCOPE_VARIABLE_VALUE_DRIFT,
        scope_ref=str(uuid.uuid4()),
        event_id=uuid.uuid4(),
        event_type_id=None,
        bucket=datetime(2026, 7, 10, 12, tzinfo=UTC),
        direction="spike",
        actual_count=2,
        expected_count=0,
        drift_field="variant",
        drift_type="value_drift",
        sample_value="x, y",
    )


def test_rule_gate_requires_include_variable_value_drifts():
    candidate = _candidate()
    assert rule_matches_anomaly(_build_rule(), candidate) is False
    enabled = _build_rule(
        include_variable_value_drifts=True,
        min_percent_delta=999,
        min_absolute_delta=999,
        min_expected_count=999,
    )
    assert rule_matches_anomaly(enabled, candidate) is True


def test_candidates_built_from_active_drifts(sync_session: Session):
    project = Project(id=uuid.uuid4(), name="P", slug="vvd-alerts", description="")
    sync_session.add(project)
    sync_session.flush()
    data_source = DataSource(
        id=uuid.uuid4(),
        name="wh",
        db_type="clickhouse",
        host="localhost",
        port=9000,
        database_name="db",
        username="u",
        password_encrypted="x",
    )
    sync_session.add(data_source)
    sync_session.flush()
    config = ScanConfig(
        id=uuid.uuid4(),
        project_id=project.id,
        data_source_id=data_source.id,
        name="scan",
        base_query="SELECT * FROM events",
    )
    event_type = EventType(
        id=uuid.uuid4(), project_id=project.id, name="pv", display_name="PV", description=""
    )
    sync_session.add_all([config, event_type])
    sync_session.flush()
    event = Event(
        id=uuid.uuid4(),
        project_id=project.id,
        event_type_id=event_type.id,
        name="Onboarding",
        description="",
        order=0,
    )
    variable = Variable(
        id=uuid.uuid4(),
        project_id=project.id,
        name="variant",
        variable_type="string",
        description="",
    )
    sync_session.add_all([event, variable])
    sync_session.flush()

    active = VariableValueDrift(
        id=uuid.uuid4(),
        project_id=project.id,
        variable_id=variable.id,
        event_id=event.id,
        observed_values=["x", "y"],
        detected_at=datetime.now(UTC),
    )
    snoozed_future = VariableValueDrift(
        id=uuid.uuid4(),
        project_id=project.id,
        variable_id=variable.id,
        event_id=event.id,
        observed_values=["z"],
        status="snoozed",
        snoozed_until=datetime.now(UTC) + timedelta(days=5),
        detected_at=datetime.now(UTC),
    )
    # uq is (variable_id, event_id) — use a second event for the snoozed row.
    event2 = Event(
        id=uuid.uuid4(),
        project_id=project.id,
        event_type_id=event_type.id,
        name="Checkout",
        description="",
        order=1,
    )
    sync_session.add(event2)
    sync_session.flush()
    snoozed_future.event_id = event2.id
    sync_session.add_all([active, snoozed_future])
    sync_session.flush()
    sync_session.add_all(
        [
            VariableValueDriftScan(variable_value_drift_id=active.id, scan_config_id=config.id),
            VariableValueDriftScan(
                variable_value_drift_id=snoozed_future.id, scan_config_id=config.id
            ),
        ]
    )
    sync_session.commit()

    candidates = load_variable_value_drift_candidates(
        sync_session, live_candidate_rows(sync_session, config)
    )

    assert len(candidates) == 1
    candidate = next(iter(candidates))
    assert candidate.scope_type == SCOPE_VARIABLE_VALUE_DRIFT
    assert candidate.scan_config_id is None
    assert candidate.owner_scan_config_ids == frozenset({config.id})
    assert candidate.scope_ref == str(active.id)
    assert candidate.event_id == event.id
    assert candidate.drift_field == "variant"
    assert candidate.drift_type == "value_drift"
    assert candidate.sample_value == "x, y"


class _NoContractAdapter:
    """Stands in for the warehouse, which this path never reaches.

    ``sync_catalog`` only queries the adapter to validate field contracts, and
    the fields seeded below declare none, so it returns before touching it.
    """


_SCAN_COLUMNS = [ColumnInfo("screen", "String"), ColumnInfo("variant_id", "String")]


def _variant_analysis() -> BreakdownAnalysis:
    """One named screen carrying a high-cardinality column, i.e. a variable."""
    return BreakdownAnalysis(
        results={
            "screen": CardinalityResult(
                column=_SCAN_COLUMNS[0],
                count=1,
                is_low=True,
                sample_values=["home"],
            ),
            "variant_id": CardinalityResult(
                column=_SCAN_COLUMNS[1],
                count=3,
                is_low=False,
                sample_values=["1", "2", "3"],
            ),
        },
        rows=[("home", "1"), ("home", "2"), ("home", "3")],
        reg_names=["screen", "variant_id"],
        json_names=[],
    )


def test_drift_detected_by_collection_is_stamped_with_the_scan_config(
    sync_session: Session, monkeypatch: pytest.MonkeyPatch
):
    """Detection and dispatch must agree on provenance.

    Seeding drift rows by hand is what hid this: alert dispatch filters on
    ``scan_config_id``, so a row the collector writes without one is detected
    and then never alerted. Drive the real path instead.
    """
    project = Project(id=uuid.uuid4(), name="P", slug="vvd-collect", description="")
    sync_session.add(project)
    sync_session.flush()
    data_source = DataSource(
        id=uuid.uuid4(),
        name="wh",
        db_type="clickhouse",
        host="localhost",
        port=9000,
        database_name="db",
        username="u",
        password_encrypted="x",
    )
    sync_session.add(data_source)
    sync_session.flush()
    event_type = EventType(
        id=uuid.uuid4(), project_id=project.id, name="pv", display_name="PV", description=""
    )
    sync_session.add(event_type)
    sync_session.flush()
    config = ScanConfig(
        id=uuid.uuid4(),
        project_id=project.id,
        data_source_id=data_source.id,
        event_type_id=event_type.id,
        name="scan",
        base_query="SELECT * FROM events",
    )
    sync_session.add_all(
        [
            config,
            FieldDefinition(
                id=uuid.uuid4(),
                event_type_id=event_type.id,
                name="screen",
                display_name="Screen",
                field_type="string",
                order=0,
            ),
            FieldDefinition(
                id=uuid.uuid4(),
                event_type_id=event_type.id,
                name="variant_id",
                display_name="Variant",
                field_type="string",
                order=1,
            ),
            Variable(
                id=uuid.uuid4(),
                project_id=project.id,
                name="variant",
                variable_type="string",
                description="",
                allowed_values=["1"],
                bindings=["variant_id"],
            ),
        ]
    )
    sync_session.commit()

    now = datetime.now(UTC)
    monkeypatch.setattr(
        metrics_catalog_sync, "analyze_cardinality", lambda *args, **kwargs: _variant_analysis()
    )
    metrics_catalog_sync.sync_catalog(
        sync_session,
        adapter=_NoContractAdapter(),
        config=config,
        columns=_SCAN_COLUMNS,
        skip_cols=set(),
        json_value_path_map={},
        scan_row_limit=50000,
        metrics_row_limit=50000,
        time_from_dt=now - timedelta(hours=1),
        time_to_dt=now,
        catalog_scan_window=None,
        is_replay=False,
    )
    sync_session.commit()

    drift = sync_session.execute(select(VariableValueDrift)).scalar_one()
    assert drift.scan_config_ids == [config.id]
    assert drift.observed_values == ["2", "3"]

    candidates = load_variable_value_drift_candidates(
        sync_session, live_candidate_rows(sync_session, config)
    )
    assert len(candidates) == 1
    assert next(iter(candidates)).scope_ref == str(drift.id)


def test_rescan_without_a_scan_config_keeps_the_existing_attribution(sync_session: Session):
    """Provenance is written once and never downgraded."""
    project = Project(id=uuid.uuid4(), name="P", slug="vvd-keep", description="")
    sync_session.add(project)
    sync_session.flush()
    data_source = DataSource(
        id=uuid.uuid4(),
        name="wh",
        db_type="clickhouse",
        host="localhost",
        port=9000,
        database_name="db",
        username="u",
        password_encrypted="x",
    )
    sync_session.add(data_source)
    sync_session.flush()
    event_type = EventType(
        id=uuid.uuid4(), project_id=project.id, name="pv", display_name="PV", description=""
    )
    config = ScanConfig(
        id=uuid.uuid4(),
        project_id=project.id,
        data_source_id=data_source.id,
        name="scan",
        base_query="SELECT * FROM events",
    )
    sync_session.add_all([event_type, config])
    sync_session.flush()
    event = Event(
        id=uuid.uuid4(),
        project_id=project.id,
        event_type_id=event_type.id,
        name="Onboarding",
        description="",
        order=0,
    )
    variable = Variable(
        id=uuid.uuid4(),
        project_id=project.id,
        name="variant",
        variable_type="string",
        description="",
        allowed_values=["a"],
    )
    field_definition = FieldDefinition(
        id=uuid.uuid4(),
        event_type_id=event_type.id,
        name="screen",
        display_name="Screen",
        field_type="string",
        order=0,
    )
    sync_session.add_all([event, variable, field_definition])
    sync_session.commit()

    def _detect(scan_config_id: uuid.UUID | None, values: list[str]) -> None:
        detect_variable_value_drifts(
            sync_session,
            project_id=project.id,
            branch_id=variable.branch_id,
            scan_config_id=scan_config_id,
            contexts={
                (variable.id, event.id, field_definition.id): ContextFacts(
                    source_column="screen",
                    value_kind="low",
                    observed_count=len(values),
                    values=values,
                )
            },
        )
        sync_session.commit()

    _detect(config.id, ["a", "x"])
    _detect(None, ["a", "x", "z"])

    # The upsert bypasses the ORM identity map — expire before re-reading.
    sync_session.expire_all()
    drift = sync_session.execute(select(VariableValueDrift)).scalar_one()
    assert drift.observed_values == ["x", "z"]
    assert drift.scan_config_ids == [config.id]

    # A second config scanning the same pair records its own ownership alongside the first.
    other_config = ScanConfig(
        id=uuid.uuid4(),
        project_id=project.id,
        data_source_id=data_source.id,
        name="second scan",
        base_query="SELECT * FROM events",
    )
    sync_session.add(other_config)
    sync_session.commit()

    _detect(other_config.id, ["a", "x", "q"])

    sync_session.expire_all()
    drift = sync_session.execute(select(VariableValueDrift)).scalar_one()
    assert drift.scan_config_ids == sorted([config.id, other_config.id], key=str)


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


@dataclass
class _TwoScans:
    """An iOS and an Android scan of one event, a rule bound to each and one for all."""

    factory: sessionmaker[Session]
    project_id: uuid.UUID
    branch_id: uuid.UUID | None
    variable_id: uuid.UUID
    event_id: uuid.UUID
    field_id: uuid.UUID
    ios: uuid.UUID
    android: uuid.UUID
    project_rule: uuid.UUID
    ios_rule: uuid.UUID
    android_rule: uuid.UUID

    def detect(self, config_id: uuid.UUID, values: list[str]) -> None:
        with self.factory() as session:
            detect_variable_value_drifts(
                session,
                project_id=self.project_id,
                branch_id=self.branch_id,
                scan_config_id=config_id,
                contexts={
                    (self.variable_id, self.event_id, self.field_id): ContextFacts(
                        source_column="screen",
                        value_kind="low",
                        observed_count=len(values),
                        values=values,
                    )
                },
            )
            session.commit()

    def dispatch(self, config_id: uuid.UUID) -> None:
        _dispatch_and_mark_sent(self.factory, config_id)

    def document(self, values: list[str]) -> None:
        with self.factory() as session:
            session.get_one(Variable, self.variable_id).allowed_values = values
            session.commit()

    def age(self, scan_id: uuid.UUID, by: timedelta) -> None:
        """Move a scan's sighting, the drift and every notification into the past."""
        with self.factory() as session:
            for sighting in session.scalars(
                select(VariableValueDriftScan).where(
                    VariableValueDriftScan.scan_config_id == scan_id
                )
            ):
                sighting.last_seen_at -= by
            for drift in session.scalars(select(VariableValueDrift)):
                drift.detected_at -= by
            for state in session.scalars(select(AlertRuleState)):
                if state.last_notified_at is not None:
                    state.last_notified_at -= by
                if state.last_anomaly_bucket is not None:
                    state.last_anomaly_bucket -= by
            session.commit()

    def drift(self) -> VariableValueDrift | None:
        with self.factory() as session:
            return session.scalars(select(VariableValueDrift)).one_or_none()

    def sent(self, rule_id: uuid.UUID) -> list[tuple[str | None, str | None]]:
        """The sample and the scan name of each delivery of one rule, in order."""
        with self.factory() as session:
            return [
                (item.sample_value, delivery.payload_snapshot["scan_name"])
                for item, delivery in session.execute(
                    select(AlertDeliveryItem, AlertDelivery)
                    .join(AlertDelivery, AlertDelivery.id == AlertDeliveryItem.delivery_id)
                    .where(AlertDelivery.rule_id == rule_id)
                    .order_by(AlertDeliveryItem.bucket)
                )
            ]

    def firing(self) -> dict[uuid.UUID, bool]:
        with self.factory() as session:
            return {
                state.rule_id: state.is_active for state in session.scalars(select(AlertRuleState))
            }


@pytest.fixture
def two_scans(sync_session_factory: sessionmaker[Session]) -> _TwoScans:
    with sync_session_factory() as session:
        project = Project(
            id=uuid.uuid4(), name="Shared", slug=f"vvd-two-{uuid.uuid4().hex[:6]}", description=""
        )
        source = DataSource(
            id=uuid.uuid4(),
            name="wh",
            db_type="clickhouse",
            host="localhost",
            port=9000,
            database_name="db",
            username="u",
            password_encrypted="x",
        )
        session.add_all([project, source])
        session.flush()
        event_type = EventType(
            id=uuid.uuid4(), project_id=project.id, name="pv", display_name="PV", description=""
        )
        scan_a = ScanConfig(
            id=uuid.uuid4(),
            project_id=project.id,
            data_source_id=source.id,
            name="ios",
            base_query="SELECT 1",
            time_column="time",
            interval="1h",
        )
        scan_b = ScanConfig(
            id=uuid.uuid4(),
            project_id=project.id,
            data_source_id=source.id,
            name="android",
            base_query="SELECT 1",
            time_column="time",
            interval="1h",
        )
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=project.id,
            type="slack",
            name="Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        session.add_all([event_type, scan_a, scan_b, destination])
        session.flush()
        event = Event(
            id=uuid.uuid4(),
            project_id=project.id,
            event_type_id=event_type.id,
            name="signup",
            description="",
            order=0,
        )
        variable = Variable(
            id=uuid.uuid4(),
            project_id=project.id,
            name="variant",
            variable_type="string",
            description="",
            allowed_values=["a"],
        )
        field_def = FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=event_type.id,
            name="screen",
            display_name="Screen",
            field_type="string",
            order=0,
        )
        project_rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            name="All scans",
            enabled=True,
            include_project_total=False,
            include_event_types=False,
            include_events=False,
            include_variable_value_drifts=True,
            cooldown_minutes=1440,
        )
        ios_rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            scan_config_id=scan_a.id,
            name="iOS only",
            enabled=True,
            include_project_total=False,
            include_event_types=False,
            include_events=False,
            include_variable_value_drifts=True,
            cooldown_minutes=1440,
        )
        android_rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=destination.id,
            scan_config_id=scan_b.id,
            name="Android only",
            enabled=True,
            include_project_total=False,
            include_event_types=False,
            include_events=False,
            include_variable_value_drifts=True,
            cooldown_minutes=1440,
        )
        session.add_all([event, variable, field_def, project_rule, ios_rule, android_rule])
        session.commit()
        return _TwoScans(
            factory=sync_session_factory,
            project_id=project.id,
            branch_id=variable.branch_id,
            variable_id=variable.id,
            event_id=event.id,
            field_id=field_def.id,
            ios=scan_a.id,
            android=scan_b.id,
            project_rule=project_rule.id,
            ios_rule=ios_rule.id,
            android_rule=android_rule.id,
        )


def test_two_scans_share_value_drift_ownership_and_send_one_alert_per_rule(
    two_scans: _TwoScans,
) -> None:
    """Two scans seeing one value drift share ownership and send one project-global alert."""
    # iOS detects and dispatches; then Android detects the same drift and dispatches;
    # then iOS dispatches again without losing ownership to Android.
    two_scans.detect(two_scans.ios, ["a", "x"])
    two_scans.dispatch(two_scans.ios)
    two_scans.detect(two_scans.android, ["a", "x"])
    two_scans.dispatch(two_scans.android)
    two_scans.dispatch(two_scans.ios)

    with two_scans.factory() as session:
        drift = session.execute(select(VariableValueDrift)).scalar_one()
        items = list(
            session.execute(
                select(AlertDeliveryItem, AlertDelivery.rule_id)
                .join(AlertDelivery, AlertDelivery.id == AlertDeliveryItem.delivery_id)
                .where(AlertDeliveryItem.scope_type == SCOPE_VARIABLE_VALUE_DRIFT)
            ).all()
        )
        counts_by_rule: dict[uuid.UUID, int] = {}
        for item, rule_id in items:
            assert item.scope_ref == str(drift.id)
            counts_by_rule[rule_id] = counts_by_rule.get(rule_id, 0) + 1
        assert counts_by_rule == {
            two_scans.project_rule: 1,
            two_scans.ios_rule: 1,
            two_scans.android_rule: 1,
        }
        states = list(
            session.execute(
                select(AlertRuleState).where(
                    AlertRuleState.scope_type == SCOPE_VARIABLE_VALUE_DRIFT,
                    AlertRuleState.scope_ref == str(drift.id),
                )
            ).scalars()
        )
        assert {state.rule_id: (state.scan_config_id, state.is_active) for state in states} == {
            two_scans.project_rule: (None, True),
            two_scans.ios_rule: (None, True),
            two_scans.android_rule: (None, True),
        }


def test_a_scan_bound_rule_quotes_its_own_scan_in_any_scans_run(two_scans: _TwoScans) -> None:
    """A run of Android sends the iOS rule's alert with iOS's value, filed under iOS."""
    two_scans.detect(two_scans.ios, ["a", "x"])
    two_scans.detect(two_scans.android, ["a", "y"])
    two_scans.dispatch(two_scans.android)

    assert two_scans.sent(two_scans.ios_rule) == [("x", "ios")]
    assert two_scans.sent(two_scans.android_rule) == [("y", "android")]
    assert two_scans.sent(two_scans.project_rule) == [("y, x", "android")]


@pytest.mark.parametrize("ios_silent_for", [timedelta(days=2), timedelta(days=60)])
def test_a_rule_bound_to_a_scan_that_stopped_seeing_a_drift_is_not_sent_again(
    two_scans: _TwoScans, ios_silent_for: timedelta
) -> None:
    """Another scan's fresh values never re-send the rule, and close it past retention."""
    two_scans.detect(two_scans.ios, ["a", "x"])
    two_scans.dispatch(two_scans.ios)
    two_scans.age(two_scans.ios, ios_silent_for)
    two_scans.detect(two_scans.ios, ["a"])
    kept = two_scans.drift()
    assert kept is not None

    two_scans.detect(two_scans.android, ["a", "y"])
    two_scans.dispatch(two_scans.android)
    two_scans.dispatch(two_scans.ios)

    drift = two_scans.drift()
    assert drift is not None
    expired = ios_silent_for > timedelta(days=30)
    assert (drift.id, drift.observed_values) == (kept.id, ["y"] if expired else ["y", "x"])
    assert two_scans.sent(two_scans.ios_rule) == [("x", "ios")]
    assert len(two_scans.sent(two_scans.project_rule)) == 2
    assert two_scans.firing() == {
        two_scans.project_rule: True,
        two_scans.ios_rule: not expired,
        two_scans.android_rule: True,
    }


def test_documenting_one_scans_value_keeps_the_drift_another_scan_still_has(
    two_scans: _TwoScans,
) -> None:
    two_scans.detect(two_scans.ios, ["a", "x"])
    two_scans.detect(two_scans.android, ["a", "y"])
    two_scans.dispatch(two_scans.android)
    before = two_scans.drift()
    assert before is not None
    assert before.observed_values == ["y", "x"]

    two_scans.document(["a", "y"])
    two_scans.detect(two_scans.android, ["a", "y"])
    two_scans.dispatch(two_scans.android)

    after = two_scans.drift()
    assert after is not None
    assert (after.id, after.observed_values) == (before.id, ["x"])
    assert after.scan_config_ids == [two_scans.ios]
    assert two_scans.firing() == {
        two_scans.project_rule: True,
        two_scans.ios_rule: True,
        two_scans.android_rule: False,
    }

    two_scans.document(["a", "x", "y"])
    two_scans.detect(two_scans.android, ["a", "y"])
    assert two_scans.drift() is None


def test_a_reopened_drift_does_not_bring_back_another_scans_accepted_value(
    two_scans: _TwoScans,
) -> None:
    two_scans.detect(two_scans.ios, ["a", "x"])
    two_scans.document(["a", "x"])
    with two_scans.factory() as session:
        session.scalars(select(VariableValueDrift)).one().status = "accepted"
        session.commit()

    two_scans.detect(two_scans.android, ["a", "z"])

    drift = two_scans.drift()
    assert drift is not None
    assert (drift.status, drift.observed_values) == ("open", ["z"])
    assert drift.scan_config_ids == [two_scans.android]


def test_a_new_value_drift_adopts_a_row_another_scan_inserts_meanwhile(
    sync_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two first detections at once share one row instead of failing on the join-table FK."""
    project = Project(
        id=uuid.uuid4(), name="Race", slug=f"vvd-race-{uuid.uuid4().hex[:6]}", description=""
    )
    source = DataSource(
        id=uuid.uuid4(),
        name="wh",
        db_type="clickhouse",
        host="localhost",
        port=9000,
        database_name="db",
        username="u",
        password_encrypted="x",
    )
    sync_session.add_all([project, source])
    sync_session.flush()
    event_type = EventType(
        id=uuid.uuid4(), project_id=project.id, name="pv", display_name="PV", description=""
    )
    scan_a = ScanConfig(
        id=uuid.uuid4(),
        project_id=project.id,
        data_source_id=source.id,
        name="ios",
        base_query="SELECT 1",
    )
    scan_b = ScanConfig(
        id=uuid.uuid4(),
        project_id=project.id,
        data_source_id=source.id,
        name="android",
        base_query="SELECT 1",
    )
    sync_session.add_all([event_type, scan_a, scan_b])
    sync_session.flush()
    event = Event(
        id=uuid.uuid4(),
        project_id=project.id,
        event_type_id=event_type.id,
        name="signup",
        description="",
        order=0,
    )
    variable = Variable(
        id=uuid.uuid4(),
        project_id=project.id,
        name="variant",
        variable_type="string",
        description="",
        allowed_values=["a"],
    )
    field_def = FieldDefinition(
        id=uuid.uuid4(),
        event_type_id=event_type.id,
        name="screen",
        display_name="Screen",
        field_type="string",
        order=0,
    )
    sync_session.add_all([event, variable, field_def])
    sync_session.commit()

    other_id = uuid.uuid4()
    real_upsert = _variable_value_drift.upsert

    def upsert_after_other_scan(session: Session, model: type, *args: object, **kwargs: object):
        if model is VariableValueDrift:
            session.execute(
                insert(VariableValueDrift).values(
                    id=other_id,
                    project_id=project.id,
                    variable_id=variable.id,
                    event_id=event.id,
                    observed_values=["from_a"],
                )
            )
            session.execute(
                insert(VariableValueDriftScan).values(
                    variable_value_drift_id=other_id,
                    scan_config_id=scan_a.id,
                    observed_values=["from_a"],
                )
            )
        real_upsert(session, model, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(_variable_value_drift, "upsert", upsert_after_other_scan)
    detect_variable_value_drifts(
        sync_session,
        project_id=project.id,
        branch_id=variable.branch_id,
        scan_config_id=scan_b.id,
        contexts={
            (variable.id, event.id, field_def.id): ContextFacts(
                source_column="screen",
                value_kind="low",
                observed_count=2,
                values=["a", "from_b"],
            )
        },
    )
    sync_session.commit()
    sync_session.expire_all()

    [row] = sync_session.execute(select(VariableValueDrift)).scalars().all()
    assert row.id == other_id
    assert row.observed_values == ["from_b", "from_a"]
    assert row.scan_config_ids == sorted([scan_a.id, scan_b.id], key=str)


def test_a_value_drift_only_another_scan_sees_is_not_filed_under_the_sending_scan(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Foreign-owned value drifts file with NULL scan_config_id when sent by another scan's run."""
    with sync_session_factory() as session:
        project = Project(
            id=uuid.uuid4(),
            name="Foreign",
            slug=f"vvd-for-{uuid.uuid4().hex[:6]}",
            description="",
        )
        source = DataSource(
            id=uuid.uuid4(),
            name="wh",
            db_type="clickhouse",
            host="localhost",
            port=9000,
            database_name="db",
            username="u",
            password_encrypted="x",
        )
        session.add_all([project, source])
        session.flush()
        scan_a = ScanConfig(
            id=uuid.uuid4(),
            project_id=project.id,
            data_source_id=source.id,
            name="Scan",
            base_query="SELECT 1",
        )
        scan_b = ScanConfig(
            id=uuid.uuid4(),
            project_id=project.id,
            data_source_id=source.id,
            name="Other scan",
            base_query="SELECT 1",
        )
        et = EventType(id=uuid.uuid4(), project_id=project.id, name="pv", display_name="PV")
        dest = AlertDestination(
            id=uuid.uuid4(),
            project_id=project.id,
            type="slack",
            name="Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        session.add_all([scan_a, scan_b, et, dest])
        session.flush()
        event = Event(id=uuid.uuid4(), project_id=project.id, event_type_id=et.id, name="signup")
        var_a = Variable(id=uuid.uuid4(), project_id=project.id, name="plan", description="")
        var_b = Variable(id=uuid.uuid4(), project_id=project.id, name="tier", description="")
        rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=dest.id,
            name="VVD",
            enabled=True,
            include_project_total=False,
            include_event_types=False,
            include_events=False,
            include_variable_value_drifts=True,
            cooldown_minutes=1440,
        )
        session.add_all([event, var_a, var_b, rule])
        session.flush()
        own = VariableValueDrift(
            id=uuid.uuid4(),
            project_id=project.id,
            variable_id=var_a.id,
            event_id=event.id,
            observed_values=["x"],
            detected_at=datetime.now(UTC),
        )
        foreign = VariableValueDrift(
            id=uuid.uuid4(),
            project_id=project.id,
            variable_id=var_b.id,
            event_id=event.id,
            observed_values=["y"],
            detected_at=datetime.now(UTC),
        )
        session.add_all([own, foreign])
        session.flush()
        session.add_all(
            [
                VariableValueDriftScan(variable_value_drift_id=own.id, scan_config_id=scan_a.id),
                VariableValueDriftScan(
                    variable_value_drift_id=foreign.id, scan_config_id=scan_b.id
                ),
            ]
        )
        session.commit()
        scan_a_id, own_id, foreign_id = scan_a.id, own.id, foreign.id

    with sync_session_factory() as session:
        config = session.get_one(ScanConfig, scan_a_id)
        metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.commit()

    with sync_session_factory() as session:
        filed = {
            item.scope_ref: (delivery.scan_config_id, delivery.payload_snapshot["scan_name"])
            for item, delivery in session.execute(
                select(AlertDeliveryItem, AlertDelivery).join(
                    AlertDelivery, AlertDelivery.id == AlertDeliveryItem.delivery_id
                )
            )
        }
    assert filed == {
        str(own_id): (scan_a_id, "Scan"),
        str(foreign_id): (None, None),
    }


@pytest.mark.parametrize(
    ("bound_to_owner", "still_seen", "kept"),
    [(True, True, True), (True, False, False), (False, True, False)],
)
def test_a_digest_of_a_scan_bound_rule_keeps_the_value_drifts_its_scan_owns(
    sync_session_factory: sessionmaker[Session], bound_to_owner: bool, still_seen: bool, kept: bool
) -> None:
    """A held value drift matches scan-bound rules by ownership at digest flush time."""
    with sync_session_factory() as session:
        project = Project(
            id=uuid.uuid4(),
            name="Digest",
            slug=f"vvd-dig-{uuid.uuid4().hex[:6]}",
            description="",
        )
        source = DataSource(
            id=uuid.uuid4(),
            name="wh",
            db_type="clickhouse",
            host="localhost",
            port=9000,
            database_name="db",
            username="u",
            password_encrypted="x",
        )
        session.add_all([project, source])
        session.flush()
        scan_a = ScanConfig(
            id=uuid.uuid4(),
            project_id=project.id,
            data_source_id=source.id,
            name="ios",
            base_query="SELECT 1",
        )
        scan_b = ScanConfig(
            id=uuid.uuid4(),
            project_id=project.id,
            data_source_id=source.id,
            name="android",
            base_query="SELECT 1",
        )
        et = EventType(id=uuid.uuid4(), project_id=project.id, name="pv", display_name="PV")
        dest = AlertDestination(
            id=uuid.uuid4(),
            project_id=project.id,
            type="slack",
            name="Slack",
            enabled=True,
            webhook_url_encrypted="secret",
            delivery_schedule_cron="* * * * *",
            last_flushed_at=datetime.now(UTC) - timedelta(hours=2),
        )
        session.add_all([scan_a, scan_b, et, dest])
        session.flush()
        event = Event(id=uuid.uuid4(), project_id=project.id, event_type_id=et.id, name="signup")
        variable = Variable(id=uuid.uuid4(), project_id=project.id, name="plan", description="")
        rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=dest.id,
            scan_config_id=scan_a.id,
            name="iOS VVD",
            enabled=True,
            include_project_total=False,
            include_event_types=False,
            include_events=False,
            include_variable_value_drifts=True,
            cooldown_minutes=1440,
        )
        session.add_all([event, variable, rule])
        session.flush()
        drift = VariableValueDrift(
            id=uuid.uuid4(),
            project_id=project.id,
            variable_id=variable.id,
            event_id=event.id,
            observed_values=["x"],
            detected_at=datetime.now(UTC),
        )
        session.add(drift)
        session.flush()
        session.add(
            VariableValueDriftScan(variable_value_drift_id=drift.id, scan_config_id=scan_a.id)
        )
        session.commit()
        scan_a_id, scan_b_id, rule_id, drift_id = scan_a.id, scan_b.id, rule.id, drift.id

    with sync_session_factory() as session:
        config = session.get_one(ScanConfig, scan_a_id)
        assert metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None) == []
        session.commit()
    if not bound_to_owner:
        with sync_session_factory() as session:
            session.get_one(AlertRule, rule_id).scan_config_id = scan_b_id
            session.commit()
    if not still_seen:
        with sync_session_factory() as session:
            for sighting in session.scalars(select(VariableValueDriftScan)):
                sighting.last_seen_at = datetime.now(UTC) - timedelta(days=31)
            session.commit()

    _run_flush(sync_session_factory)

    with sync_session_factory() as session:
        sent = session.scalars(select(AlertDeliveryItem.scope_ref)).all()
        assert sent == ([str(drift_id)] if kept else [])
        assert session.scalars(select(AlertPendingItem)).all() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("intervals", "firing"), [((None, None), 0), (("1h", None), 0), (("1h", "1w"), 1)]
)
async def test_a_value_drift_monitor_fires_for_the_longest_interval_of_its_scans(
    client: AsyncClient, intervals: tuple[str | None, str | None], firing: int
) -> None:
    """Monitor rollup resolves the longest owning scan interval for project-global value drifts."""
    slug = f"vvd-mon-{uuid.uuid4().hex[:6]}"
    proj = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert proj.status_code == 201, proj.text
    project_id = uuid.UUID(proj.json()["id"])
    base = f"/api/v1/projects/{slug}"
    dest = await client.post(
        f"{base}/alert-destinations",
        json={
            "type": "slack",
            "name": "Slack",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T1/B1/vvd-monitor",
        },
    )
    assert dest.status_code == 201, dest.text
    rule = await client.post(
        f"{base}/alert-destinations/{dest.json()['id']}/rules",
        json={"name": "VVD", "include_variable_value_drifts": True},
    )
    assert rule.status_code == 201, rule.text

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
        et = EventType(id=uuid.uuid4(), project_id=project_id, name="pv", display_name="PV")
        session.add_all([ds, et])
        await session.flush()
        first = ScanConfig(
            id=uuid.uuid4(),
            project_id=project_id,
            data_source_id=ds.id,
            name="first",
            base_query="SELECT 1",
            interval=intervals[0],
        )
        second = ScanConfig(
            id=uuid.uuid4(),
            project_id=project_id,
            data_source_id=ds.id,
            name="second",
            base_query="SELECT 1",
            interval=intervals[1],
        )
        event = Event(id=uuid.uuid4(), project_id=project_id, event_type_id=et.id, name="signup")
        variable = Variable(id=uuid.uuid4(), project_id=project_id, name="plan", description="")
        session.add_all([first, second, event, variable])
        await session.flush()
        drift = VariableValueDrift(
            id=uuid.uuid4(),
            project_id=project_id,
            variable_id=variable.id,
            event_id=event.id,
            observed_values=["x"],
            detected_at=datetime.now(UTC) - timedelta(days=5),
        )
        session.add(drift)
        await session.flush()
        session.add_all(
            [
                VariableValueDriftScan(variable_value_drift_id=drift.id, scan_config_id=first.id),
                VariableValueDriftScan(variable_value_drift_id=drift.id, scan_config_id=second.id),
                AlertRuleState(
                    rule_id=uuid.UUID(rule.json()["id"]),
                    scope_type=SCOPE_VARIABLE_VALUE_DRIFT,
                    scope_ref=str(drift.id),
                    is_active=True,
                    last_anomaly_bucket=datetime.now(UTC) - timedelta(days=5),
                ),
            ]
        )
        await session.commit()

    resp = await client.get(f"{base}/monitors/{rule.json()['id']}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["firing_scope_count"] == firing


def test_event_merge_absorbs_source_value_drift_scan_ownership(sync_session: Session) -> None:
    """When two events with the same value drift merge, the surviving row keeps both owners."""
    project = Project(
        id=uuid.uuid4(), name="Merge", slug=f"vvd-mrg-{uuid.uuid4().hex[:6]}", description=""
    )
    source = DataSource(
        id=uuid.uuid4(),
        name="wh",
        db_type="clickhouse",
        host="localhost",
        port=9000,
        database_name="db",
        username="u",
        password_encrypted="x",
    )
    sync_session.add_all([project, source])
    sync_session.flush()
    scan_a = ScanConfig(
        id=uuid.uuid4(),
        project_id=project.id,
        data_source_id=source.id,
        name="ios",
        base_query="SELECT 1",
    )
    scan_b = ScanConfig(
        id=uuid.uuid4(),
        project_id=project.id,
        data_source_id=source.id,
        name="android",
        base_query="SELECT 1",
    )
    et = EventType(id=uuid.uuid4(), project_id=project.id, name="pv", display_name="PV")
    variable = Variable(id=uuid.uuid4(), project_id=project.id, name="plan", description="")
    sync_session.add_all([scan_a, scan_b, et, variable])
    sync_session.flush()
    target_event = Event(id=uuid.uuid4(), project_id=project.id, event_type_id=et.id, name="target")
    source_event = Event(id=uuid.uuid4(), project_id=project.id, event_type_id=et.id, name="source")
    sync_session.add_all([target_event, source_event])
    sync_session.flush()
    target_drift = VariableValueDrift(
        id=uuid.uuid4(),
        project_id=project.id,
        variable_id=variable.id,
        event_id=target_event.id,
        observed_values=["a"],
    )
    source_drift = VariableValueDrift(
        id=uuid.uuid4(),
        project_id=project.id,
        variable_id=variable.id,
        event_id=source_event.id,
        observed_values=["b"],
    )
    sync_session.add_all([target_drift, source_drift])
    sync_session.flush()
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    sync_session.add_all(
        [
            VariableValueDriftScan(
                variable_value_drift_id=target_drift.id,
                scan_config_id=scan_a.id,
                last_seen_at=t0,
                observed_values=["a"],
            ),
            VariableValueDriftScan(
                variable_value_drift_id=source_drift.id,
                scan_config_id=scan_b.id,
                last_seen_at=t0,
                observed_values=["b"],
            ),
        ]
    )
    sync_session.commit()

    _move_variable_value_drifts(sync_session, source=source_event, target=target_event)
    sync_session.commit()
    sync_session.expire_all()

    [remaining] = sync_session.execute(select(VariableValueDrift)).scalars().all()
    assert remaining.id == target_drift.id
    assert remaining.observed_values == ["a", "b"]
    assert {scan.scan_config_id: scan.observed_values for scan in remaining.scans} == {
        scan_a.id: ["a"],
        scan_b.id: ["b"],
    }
    assert remaining.scan_config_ids == sorted([scan_a.id, scan_b.id], key=str)


@pytest.mark.asyncio
async def test_deleting_a_scan_removes_only_value_drifts_with_no_other_owner(
    client: AsyncClient,
) -> None:
    """Deleting a scan drops solo untriaged value drifts; shared, triaged, and unowned stay."""
    slug = f"vvd-del-{uuid.uuid4().hex[:6]}"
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
            for name in ("shared_v", "solo_v", "triaged_v", "unowned_v")
        )
        event = Event(id=uuid.uuid4(), project_id=project_id, event_type_id=et.id, name="signup")
        session.add_all([scan_a, scan_b, v_shared, v_solo, v_triaged, v_unowned, event])
        await session.flush()

        shared = VariableValueDrift(
            id=uuid.uuid4(),
            project_id=project_id,
            variable_id=v_shared.id,
            event_id=event.id,
            observed_values=["x", "y"],
        )
        solo = VariableValueDrift(
            id=uuid.uuid4(),
            project_id=project_id,
            variable_id=v_solo.id,
            event_id=event.id,
            observed_values=["x"],
        )
        triaged = VariableValueDrift(
            id=uuid.uuid4(),
            project_id=project_id,
            variable_id=v_triaged.id,
            event_id=event.id,
            observed_values=["x"],
            status="false_positive",
        )
        unowned = VariableValueDrift(
            id=uuid.uuid4(),
            project_id=project_id,
            variable_id=v_unowned.id,
            event_id=event.id,
            observed_values=["x"],
        )
        session.add_all([shared, solo, triaged, unowned])
        await session.flush()
        session.add_all(
            [
                VariableValueDriftScan(
                    variable_value_drift_id=shared.id,
                    scan_config_id=scan_a.id,
                    observed_values=["x"],
                ),
                VariableValueDriftScan(
                    variable_value_drift_id=shared.id,
                    scan_config_id=scan_b.id,
                    observed_values=["y"],
                ),
                VariableValueDriftScan(variable_value_drift_id=solo.id, scan_config_id=scan_a.id),
                VariableValueDriftScan(
                    variable_value_drift_id=triaged.id, scan_config_id=scan_a.id
                ),
            ]
        )
        await session.commit()
        scan_a_id, scan_b_id = scan_a.id, scan_b.id
        shared_id, solo_id, triaged_id, unowned_id = shared.id, solo.id, triaged.id, unowned.id

    resp = await client.delete(f"/api/v1/projects/{slug}/scans/{scan_a_id}")
    assert resp.status_code == 204, resp.text

    listed = await client.get(f"/api/v1/projects/{slug}/properties/drifts")
    assert listed.status_code == 200, listed.text
    by_id = {uuid.UUID(item["id"]): item for item in listed.json()["items"]}
    assert solo_id not in by_id
    assert set(by_id) == {shared_id, triaged_id, unowned_id}
    assert by_id[shared_id]["scan_config_ids"] == [str(scan_b_id)]
    assert by_id[shared_id]["observed_values"] == ["y"]
    assert by_id[triaged_id]["observed_values"] == ["x"]
    assert by_id[triaged_id]["scan_config_ids"] == []
    assert by_id[unowned_id]["scan_config_ids"] == []

    # Deleting scan B now removes the previously shared drift too.
    resp2 = await client.delete(f"/api/v1/projects/{slug}/scans/{scan_b_id}")
    assert resp2.status_code == 204, resp2.text

    listed2 = await client.get(f"/api/v1/projects/{slug}/properties/drifts")
    assert {uuid.UUID(item["id"]) for item in listed2.json()["items"]} == {triaged_id, unowned_id}


@pytest.mark.asyncio
async def test_deleting_a_data_source_removes_value_drifts_all_its_scans_own(
    client: AsyncClient,
) -> None:
    """A value drift two doomed scans share goes; one a scan on another source sees stays."""
    slug = f"vvd-ds-{uuid.uuid4().hex[:6]}"
    proj = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert proj.status_code == 201, proj.text
    project_id = uuid.UUID(proj.json()["id"])

    async with TestSessionLocal() as session:
        doomed_ds = DataSource(
            id=uuid.uuid4(),
            name=f"wh-doomed-{uuid.uuid4().hex[:6]}",
            db_type="clickhouse",
            host="localhost",
            port=9000,
            database_name="db",
            username="u",
            password_encrypted="",
        )
        other_ds = DataSource(
            id=uuid.uuid4(),
            name=f"wh-other-{uuid.uuid4().hex[:6]}",
            db_type="clickhouse",
            host="localhost",
            port=9000,
            database_name="db",
            username="u",
            password_encrypted="",
        )
        et = EventType(id=uuid.uuid4(), project_id=project_id, name="track", display_name="Track")
        session.add_all([doomed_ds, other_ds, et])
        await session.flush()
        scan_a = ScanConfig(
            id=uuid.uuid4(),
            project_id=project_id,
            data_source_id=doomed_ds.id,
            name="ios",
            base_query="SELECT 1",
        )
        scan_b = ScanConfig(
            id=uuid.uuid4(),
            project_id=project_id,
            data_source_id=doomed_ds.id,
            name="android",
            base_query="SELECT 1",
        )
        other_scan = ScanConfig(
            id=uuid.uuid4(),
            project_id=project_id,
            data_source_id=other_ds.id,
            name="web",
            base_query="SELECT 1",
        )
        v_doomed = Variable(id=uuid.uuid4(), project_id=project_id, name="doomed_v", description="")
        v_kept = Variable(id=uuid.uuid4(), project_id=project_id, name="kept_v", description="")
        event = Event(id=uuid.uuid4(), project_id=project_id, event_type_id=et.id, name="signup")
        session.add_all([scan_a, scan_b, other_scan, v_doomed, v_kept, event])
        await session.flush()
        doomed_drift = VariableValueDrift(
            id=uuid.uuid4(),
            project_id=project_id,
            variable_id=v_doomed.id,
            event_id=event.id,
            observed_values=["x"],
        )
        kept_drift = VariableValueDrift(
            id=uuid.uuid4(),
            project_id=project_id,
            variable_id=v_kept.id,
            event_id=event.id,
            observed_values=["y"],
        )
        session.add_all([doomed_drift, kept_drift])
        await session.flush()
        session.add_all(
            [
                VariableValueDriftScan(
                    variable_value_drift_id=doomed_drift.id, scan_config_id=scan_a.id
                ),
                VariableValueDriftScan(
                    variable_value_drift_id=doomed_drift.id, scan_config_id=scan_b.id
                ),
                VariableValueDriftScan(
                    variable_value_drift_id=kept_drift.id, scan_config_id=scan_a.id
                ),
                VariableValueDriftScan(
                    variable_value_drift_id=kept_drift.id,
                    scan_config_id=other_scan.id,
                    observed_values=["y"],
                ),
            ]
        )
        await session.commit()
        doomed_ds_id, other_scan_id, kept_id = doomed_ds.id, other_scan.id, kept_drift.id

    resp = await client.delete(f"/api/v1/data-sources/{doomed_ds_id}")
    assert resp.status_code == 204, resp.text

    async with TestSessionLocal() as session:
        [left] = (await session.scalars(select(VariableValueDrift))).all()
        assert (left.id, left.scan_config_ids) == (kept_id, [other_scan_id])
