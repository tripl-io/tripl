"""Every kind the dependency graph knows is named, linked and resolved by one table."""

from __future__ import annotations

import uuid
from typing import Any, get_args

import pytest

from tripl.models.alert_rule import AlertRule
from tripl.models.anomaly_scope_override import AnomalyScopeOverride
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.event_type_relation import EventTypeRelation
from tripl.models.fact_table import FactTable
from tripl.models.field_definition import FieldDefinition
from tripl.models.metric_definition import MetricDefinition
from tripl.models.scan_config import ScanConfig
from tripl.models.variable import Variable
from tripl.schemas.dependency import DependencyEdgeKind, DependencyEntityKind
from tripl.services.plan import dependency_service
from tripl.services.plan.dependency_edges import _DESCRIBED, _edge, display_name
from tripl.services.plan.dependency_locate import Scope

_ID = uuid.uuid4()
_TYPE = EventType(id=uuid.uuid4(), name="se", display_name="Structured")

# One row of every kind, the name it shows and the page it links to.
_ROWS: list[tuple[str, Any, str, str | None]] = [
    ("event", Event(id=_ID, name="open"), "open", f"monitoring/event/{_ID}"),
    ("event_type", EventType(id=_ID, name="se", display_name=""), "se", f"event-types/{_ID}"),
    ("field", FieldDefinition(id=_ID, name="action", event_type=_TYPE), "se.action", None),
    ("variable", Variable(id=_ID, name="kind"), "kind", f"variables/{_ID}"),
    (
        "metric",
        MetricDefinition(id=_ID, name="dau", display_name="Active users"),
        "Active users",
        f"monitoring/metric/{_ID}",
    ),
    (
        "fact_table",
        FactTable(id=_ID, name="orders", display_name="Orders"),
        "Orders",
        f"metrics/fact-tables/{_ID}/edit",
    ),
    ("alert_rule", AlertRule(id=_ID, name="drop"), "drop", f"monitors/{_ID}"),
    ("relation", EventTypeRelation(id=_ID, relation_type="belongs_to"), "belongs_to", "relations"),
    ("scan_config", ScanConfig(id=_ID, name="hourly"), "hourly", f"scans/{_ID}"),
    (
        "detection_override",
        AnomalyScopeOverride(id=_ID, scope_type="event", scope_ref="42", scope_name=None),
        "event 42",
        "settings/monitoring",
    ),
]


@pytest.mark.parametrize(("kind", "row", "name", "path"), _ROWS, ids=[row[0] for row in _ROWS])
def test_an_edge_takes_its_kind_name_and_link_from_the_row(
    kind: str, row: Any, name: str, path: str | None
) -> None:
    session: Any = None
    scope = Scope(session, uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), slug="web", org_slug="acme")
    edge = _edge(scope, row, "uses", "possible")
    assert (edge.kind, edge.id, edge.name) == (kind, _ID, name)
    assert (edge.relation, edge.certainty) == ("uses", "possible")
    assert edge.url_hint == (None if path is None else f"/o/acme/p/web/{path}")
    assert display_name(row) == name
    assert _edge(scope, row, "uses", name="shown").name == "shown"


def test_no_kind_is_left_out() -> None:
    edge_kinds = set(get_args(DependencyEdgeKind))
    assert {kind for kind, _name in _DESCRIBED.values()} == edge_kinds
    assert {row[0] for row in _ROWS} == edge_kinds
    assert set(dependency_service._RESOLVERS) == set(get_args(DependencyEntityKind))
