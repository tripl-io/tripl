"""Live dispatch and the rule replay read one candidate loader and one renderer."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

import tripl
from tripl.alert_templates import ALERT_ITEM_TEMPLATE_VARIABLES, DEFAULT_ALERT_ITEMS_TEMPLATES
from tripl.alerting_matching import DriftAlertCandidate
from tripl.models.alert_delivery_item import SCOPE_NAME_MAX_LEN, AlertDeliveryItem
from tripl.models.data_source import DataSource
from tripl.models.distribution_drift import DistributionDrift
from tripl.models.domain_enums import DistributionDriftBand, MetricScopeType
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.property_drift import PropertyDrift, PropertyDriftScan
from tripl.models.release_regression import ReleaseRegression
from tripl.models.scan_config import ScanConfig
from tripl.models.schema_drift import SchemaDrift
from tripl.models.variable import Variable
from tripl.models.variable_value_drift import VariableValueDrift, VariableValueDriftScan
from tripl.schemas.alerting import SimulatedRuleFiring
from tripl.services.alerting.alerting_rendering import build_items_text, render_firing_item
from tripl.services.alerting.candidates import (
    CandidateRows,
    ReplayRows,
    build_alert_scope_names,
    load_distribution_drift_candidates,
    load_drift_candidates,
    load_metric_units,
    load_property_drift_candidates,
    load_release_regression_candidates,
    load_schema_drift_candidates,
    load_variable_value_drift_candidates,
)
from tripl.tests._import_graph import read_imports
from tripl.worker.tasks.metrics.signals import live_candidate_rows

_NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
_RECENT = _NOW - timedelta(days=1)


@dataclass
class _World:
    session: Session
    project_id: uuid.UUID
    scan: ScanConfig
    other_scan: ScanConfig
    event_type_id: uuid.UUID
    event_id: uuid.UUID
    variable_id: uuid.UUID

    def live(self, scan: ScanConfig) -> CandidateRows:
        return live_candidate_rows(self.session, scan)

    def replay(self, *, days: int = 7) -> CandidateRows:
        now = datetime.now(UTC)
        return ReplayRows(
            project_id=self.project_id,
            window_from=now - timedelta(days=days),
            window_to=now,
            now=now,
        )


@pytest.fixture
def world(sync_session: Session) -> _World:
    project = Project(id=uuid.uuid4(), name="P", slug="candidates", description="")
    source = DataSource(
        id=uuid.uuid4(),
        name="wh",
        db_type="clickhouse",
        host="h",
        port=8123,
        database_name="d",
        username="u",
        password_encrypted="",
    )
    sync_session.add_all([project, source])
    sync_session.flush()
    scans = [
        ScanConfig(
            id=uuid.uuid4(),
            data_source_id=source.id,
            project_id=project.id,
            name=name,
            base_query="SELECT 1",
            cardinality_threshold=100,
            interval="1h",
            app_version_column="app_version",
        )
        for name in ("a", "b")
    ]
    event_type = EventType(
        id=uuid.uuid4(), project_id=project.id, name="t", display_name="Type", description=""
    )
    variable = Variable(id=uuid.uuid4(), project_id=project.id, name="tier", description="")
    # No settling allowance, so the newest distribution bucket is the judged one.
    settings = ProjectAnomalySettings(project_id=project.id, anomaly_ingestion_settling_minutes=0)
    sync_session.add_all([*scans, event_type, variable, settings])
    sync_session.flush()
    event = Event(
        id=uuid.uuid4(),
        project_id=project.id,
        event_type_id=event_type.id,
        name="signup",
        description="",
    )
    sync_session.add(event)
    sync_session.commit()
    return _World(
        sync_session, project.id, scans[0], scans[1], event_type.id, event.id, variable.id
    )


def _schema(w: _World, scan_id: uuid.UUID | None, at: datetime) -> SchemaDrift:
    return SchemaDrift(
        event_type_id=w.event_type_id,
        scan_config_id=scan_id,
        field_name="total",
        drift_type="new_field",
        sample_value="x" * 600,
        detected_at=at,
    )


def _distribution(w: _World, scan_id: uuid.UUID | None, at: datetime) -> DistributionDrift:
    assert scan_id is not None
    return DistributionDrift(
        scan_config_id=scan_id,
        event_type_id=None,
        field_name="platform",
        bucket=at,
        psi=0.4,
        band=DistributionDriftBand.significant.value,
        baseline_total=100,
        current_total=120,
        top_movers=[{"value": "ios", "baseline_share": 0.1, "current_share": 0.3}],
    )


def _regression(w: _World, scan_id: uuid.UUID | None, at: datetime) -> ReleaseRegression:
    assert scan_id is not None
    return ReleaseRegression(
        scan_config_id=scan_id,
        scope_type="event",
        scope_ref=str(w.event_id),
        event_id=w.event_id,
        app_version_column="app_version",
        version="2.1.0",
        previous_version="2.0.0",
        kind="volume_drop",
        observed_count=10,
        expected_count=200.0,
        ratio=0.05,
        share_prev=0.1,
        share_new=0.0,
        release_share=0.33,
        window_from=at - timedelta(hours=51),
        window_to=at,
    )


def _value(w: _World, scan_id: uuid.UUID | None, at: datetime) -> VariableValueDrift:
    drift = VariableValueDrift(
        id=uuid.uuid4(),
        project_id=w.project_id,
        variable_id=w.variable_id,
        event_id=w.event_id,
        observed_values=["gold", "silver"],
        detected_at=at,
    )
    if scan_id is not None:
        drift.scans.append(
            VariableValueDriftScan(
                variable_value_drift_id=drift.id,
                scan_config_id=scan_id,
                last_seen_at=at,
                observed_values=["gold", "silver"],
            )
        )
    return drift


def _property(w: _World, scan_id: uuid.UUID | None, at: datetime) -> PropertyDrift:
    drift = PropertyDrift(
        id=uuid.uuid4(),
        project_id=w.project_id,
        variable_id=w.variable_id,
        event_id=w.event_id,
        kind="missing_required",
        detail={"presence_rate": 0.4, "threshold": 0.9},
        detected_at=at,
    )
    if scan_id is not None:
        drift.scans.append(
            PropertyDriftScan(property_drift_id=drift.id, scan_config_id=scan_id, last_seen_at=at)
        )
    return drift


type _Loader = Callable[[Session, CandidateRows], list[DriftAlertCandidate]]
type _MakeRow = Callable[[_World, uuid.UUID | None, datetime], object]

_FAMILIES: dict[str, tuple[_Loader, _MakeRow]] = {
    "schema": (load_schema_drift_candidates, _schema),
    "distribution": (load_distribution_drift_candidates, _distribution),
    "release_regression": (load_release_regression_candidates, _regression),
    "variable_value_drift": (load_variable_value_drift_candidates, _value),
    "property_drift": (load_property_drift_candidates, _property),
}
_every_family = pytest.mark.parametrize("family", list(_FAMILIES))


def _add(w: _World, family: str, scan_id: uuid.UUID | None, at: datetime) -> None:
    w.session.add(_FAMILIES[family][1](w, scan_id, at))
    w.session.commit()


@_every_family
def test_one_row_becomes_the_same_candidate_live_and_replayed(world: _World, family: str) -> None:
    _add(world, family, world.scan.id, _RECENT)
    load = _FAMILIES[family][0]

    (live,) = load(world.session, world.live(world.scan))
    (replayed,) = load(world.session, world.replay())

    assert live == replayed
    if family in ("property_drift", "variable_value_drift"):
        assert live.scan_config_id is None
        assert live.owner_scan_config_ids == frozenset({world.scan.id})
    else:
        assert (live.scope_type, live.scan_config_id) == (family, world.scan.id)
    assert load_drift_candidates(world.session, world.replay()) == [replayed]


@_every_family
def test_live_asks_one_scan_and_the_replay_the_project(world: _World, family: str) -> None:
    _add(world, family, world.other_scan.id, _RECENT)
    load = _FAMILIES[family][0]

    if family in ("property_drift", "variable_value_drift"):
        # Project-global scope: every scan sees owned drifts so shared state does
        # not close early; scan-bound rules filter on ``owner_scan_config_ids``.
        (candidate,) = load(world.session, world.live(world.scan))
        assert candidate.owner_scan_config_ids == frozenset({world.other_scan.id})
    else:
        assert load(world.session, world.live(world.scan)) == []
    assert len(load(world.session, world.live(world.other_scan))) == 1
    assert len(load(world.session, world.replay())) == 1


@_every_family
def test_the_replay_is_bounded_by_its_window(world: _World, family: str) -> None:
    """Live keeps a ten-day-old row: retention, or no time bound at all."""
    _add(world, family, world.scan.id, _NOW - timedelta(days=10))
    load = _FAMILIES[family][0]

    assert len(load(world.session, world.live(world.scan))) == 1
    assert load(world.session, world.replay(days=7)) == []
    assert len(load(world.session, world.replay(days=11))) == 1


@pytest.mark.parametrize("family", ["schema", "variable_value_drift", "property_drift"])
def test_a_row_whose_scan_was_deleted_is_on_neither_path(world: _World, family: str) -> None:
    _add(world, family, None, _RECENT)
    load = _FAMILIES[family][0]

    assert load(world.session, world.live(world.scan)) == []
    assert load(world.session, world.replay()) == []


@pytest.mark.parametrize("column", [None, ""])
def test_a_cleared_version_column_silences_regressions_on_both_paths(
    world: _World, column: str | None
) -> None:
    _add(world, "release_regression", world.scan.id, _RECENT)
    world.scan.app_version_column = column
    world.session.commit()

    assert load_release_regression_candidates(world.session, world.live(world.scan)) == []
    assert load_release_regression_candidates(world.session, world.replay()) == []


def _candidate(scope_type: str, **fields: object) -> DriftAlertCandidate:
    values: dict[str, object] = {
        "id": uuid.uuid4(),
        "scan_config_id": uuid.uuid4(),
        "scope_type": scope_type,
        "scope_ref": "not-a-uuid",
        "event_id": None,
        "event_type_id": None,
        "bucket": _RECENT,
        "direction": "spike",
        "actual_count": 1.0,
        "expected_count": 0.0,
        "drift_field": None,
        "drift_type": None,
        "sample_value": None,
        **fields,
    }
    return DriftAlertCandidate(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize("scope_type", [scope.value for scope in MetricScopeType])
@pytest.mark.parametrize("anchor", ["none", "deleted"])
def test_every_scope_gets_a_label_without_its_entity(
    sync_session: Session, scope_type: str, anchor: str
) -> None:
    """A malformed or deleted reference falls back; it never raises and is never missing."""
    ids = {"event_id": uuid.uuid4(), "event_type_id": uuid.uuid4()} if anchor == "deleted" else {}
    candidate = _candidate(scope_type, **ids)

    names = build_alert_scope_names(sync_session, [candidate])

    assert set(names) == {(scope_type, "not-a-uuid")}
    assert 0 < len(names[(scope_type, "not-a-uuid")]) <= SCOPE_NAME_MAX_LEN


def test_labels_name_the_entity_the_signal_hangs_on(world: _World) -> None:
    event = {"event_id": world.event_id}
    event_type = {"event_type_id": world.event_type_id}
    cases = [
        (_candidate("project_total"), "All events"),
        (_candidate("event", scope_ref=str(world.event_id), **event), "signup"),
        (_candidate("event_type", scope_ref=str(world.event_type_id), **event_type), "Type"),
        (_candidate("schema", drift_field="f", **event_type), "Type.f"),
        (_candidate("distribution", scope_ref="d1", drift_field="f", **event_type), "Type.f"),
        (_candidate("distribution", scope_ref="d2", drift_field="f"), "All events.f"),
        (_candidate("variable_value_drift", drift_field="v", **event), "signup.v"),
        (_candidate("property_drift", scope_ref="p1", drift_field="v", **event), "signup.v"),
        (_candidate("property_drift", scope_ref="p2", drift_field="v"), "All events.v"),
        (_candidate("release_regression", scope_ref="r1", **event), "signup"),
        (_candidate("release_regression", scope_ref="r2", **event_type), "Type"),
        (_candidate("lifecycle", drift_field="successor", **event), "signup"),
        (_candidate("source_freshness", drift_field="Nightly"), "Nightly"),
    ]

    names = build_alert_scope_names(world.session, [candidate for candidate, _ in cases])

    assert [names[(c.scope_type, c.scope_ref)] for c, _ in cases] == [name for _, name in cases]


def test_metric_units_skip_refs_that_name_no_metric(sync_session: Session) -> None:
    assert load_metric_units(sync_session, ["not-a-uuid", str(uuid.uuid4())]) == {}


@pytest.mark.parametrize("scope_type", [scope.value for scope in MetricScopeType])
@pytest.mark.parametrize("message_format", list(DEFAULT_ALERT_ITEMS_TEMPLATES))
def test_every_item_variable_previews_as_it_is_sent(scope_type: str, message_format: str) -> None:
    """The whole variable list, except the sentence's hour span, which a replay cannot know."""
    shared = {
        "scope_type": scope_type,
        "scope_ref": "ref",
        "scope_name": "a_b <c> & d",
        "event_id": None,
        "event_type_id": None,
        "drift_field": "field_1",
        "drift_type": None,
        "sample_value": "x*y",
        "bucket": _RECENT,
        "window_from": _RECENT - timedelta(hours=51),
        "direction": "drop",
        "actual_count": 0.25,
        "expected_count": 0.5,
        "absolute_delta": 0.25,
        "percent_delta": 50.0,
    }
    template = "\n".join(f"{name}=${{{name}}}" for name in sorted(ALERT_ITEM_TEMPLATE_VARIABLES))

    previewed = render_firing_item(
        SimulatedRuleFiring(anomaly_id=uuid.uuid4(), **shared),
        message_format=message_format,
        items_template=template,
    )
    sent = build_items_text(
        [AlertDeliveryItem(id=uuid.uuid4(), delivery_id=uuid.uuid4(), **shared)],
        message_format=message_format,
        items_template=template,
    )

    assert previewed == sent
    assert not [name for name in ALERT_ITEM_TEMPLATE_VARIABLES if f"${{{name}}}" in previewed]


def test_the_shared_loader_never_loads_the_numeric_stack() -> None:
    """The request path imports the loader; numpy and statsmodels stay in the worker."""
    _, imports = read_imports(Path(tripl.__file__).parent)
    reached: set[str] = set()
    pending = {"tripl.services.alerting.candidates"}
    while pending:
        module = pending.pop()
        reached.add(module)
        pending |= {i.target for i in imports if i.source == module and not i.deferred} - reached
    assert "tripl.core.analyzers.anomaly_detector" not in reached
    assert not {module for module in reached if module.startswith("tripl.worker")}
