"""Value drift for fields an author wrote as exactly one ``${variable}`` token.

The planner only produces variable observations for a high-cardinality column or
a JSON path, so a variable documented on a low-cardinality column (three store
products, four platforms) was never checked against its documented list. The
author's token is what says the field carries the variable; these tests pin that
the scan now reads the raw values behind it and leaves everything else alone.

Above the threshold the plan carries the planner's template instead of the raw
values, so this path has nothing to read there and the planner's own
observations remain the only evidence.
"""

from __future__ import annotations

import importlib.util
import uuid
from itertools import product
from pathlib import Path
from types import ModuleType

import pytest
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.adapters.base import ColumnInfo
from tripl.core.analyzers._event_generator_variables import ContextFacts
from tripl.core.analyzers._variable_value_drift import (
    canonical_value,
    detect_variable_value_drifts,
)
from tripl.core.analyzers.cardinality import BreakdownAnalysis, CardinalityResult
from tripl.core.analyzers.event_generator import GenerationResult, generate_events
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.project import Project
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.models.variable_value import VariableValue
from tripl.models.variable_value_drift import VariableValueDrift

IDENTITY = "Trial Started"


def _analysis(products: list[str], *, threshold: int) -> BreakdownAnalysis:
    """One identity (``event_name``) observed with each of ``products``."""
    is_low = len(products) <= threshold
    results = {
        "event_name": CardinalityResult(
            column=ColumnInfo("event_name", "String"),
            count=1,
            is_low=True,
            sample_values=[IDENTITY],
        ),
        "product_id": CardinalityResult(
            column=ColumnInfo("product_id", "String"),
            count=len(products),
            is_low=is_low,
            sample_values=list(products),
        ),
    }
    rows: list[tuple[object, ...]] = [tuple(combo) for combo in product([IDENTITY], products)]
    return BreakdownAnalysis(
        results=results,
        rows=rows,
        reg_names=["event_name", "product_id"],
        json_names=[],
    )


def _seed(
    session: Session, *, authored_value: str, allowed: list[str]
) -> tuple[Project, EventType, dict[str, FieldDefinition], Event, Variable]:
    project = Project(id=uuid.uuid4(), name="Shop", slug="shop", description="")
    session.add(project)
    session.flush()
    event_type = EventType(
        id=uuid.uuid4(),
        project_id=project.id,
        name="purchase",
        display_name="Purchase",
        description="",
    )
    session.add(event_type)
    session.flush()
    fields = {
        name: FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=event_type.id,
            name=name,
            display_name=name,
            field_type="string",
            order=order,
        )
        for order, name in enumerate(("event_name", "product_id"))
    }
    session.add_all(fields.values())
    variable = Variable(
        id=uuid.uuid4(),
        project_id=project.id,
        name="product_id",
        variable_type="string",
        description="",
        allowed_values=list(allowed),
    )
    event = Event(
        id=uuid.uuid4(),
        project_id=project.id,
        event_type_id=event_type.id,
        name=IDENTITY,
        source_name=IDENTITY,
        description="",
        order=0,
        status="live",
    )
    session.add_all([variable, event])
    session.flush()
    session.add_all(
        [
            EventFieldValue(
                id=uuid.uuid4(),
                event_id=event.id,
                field_definition_id=fields["event_name"].id,
                value=IDENTITY,
                is_authored=True,
            ),
            EventFieldValue(
                id=uuid.uuid4(),
                event_id=event.id,
                field_definition_id=fields["product_id"].id,
                value=authored_value,
                is_authored=True,
            ),
        ]
    )
    session.commit()
    return project, event_type, fields, event, variable


def _scan(
    session: Session,
    project: Project,
    event_type: EventType,
    fields: dict[str, FieldDefinition],
    products: list[str],
    *,
    threshold: int = 100,
) -> GenerationResult:
    result = generate_events(
        session,
        project.id,
        event_type.id,
        _analysis(products, threshold=threshold),
        fields,
        cardinality_threshold=threshold,
        event_name_format="{event_name}",
    )
    session.commit()
    return result


def _drifts(session: Session, project: Project) -> list[VariableValueDrift]:
    return list(
        session.execute(
            select(VariableValueDrift).where(VariableValueDrift.project_id == project.id)
        ).scalars()
    )


def test_a_low_cardinality_column_reports_the_undocumented_value(sync_session: Session) -> None:
    project, event_type, fields, event, variable = _seed(
        sync_session, authored_value="${product_id}", allowed=["prod_monthly", "prod_annual"]
    )

    result = _scan(
        sync_session, project, event_type, fields, ["prod_monthly", "prod_annual", "prod_weekly"]
    )

    assert result.events_created == 0
    (drift,) = _drifts(sync_session, project)
    assert (drift.variable_id, drift.event_id) == (variable.id, event.id)
    assert drift.observed_values == ["prod_weekly"]
    assert drift.status == "open"


def test_documented_values_raise_nothing(sync_session: Session) -> None:
    project, event_type, fields, _event, _variable = _seed(
        sync_session, authored_value="${product_id}", allowed=["prod_monthly", "prod_annual"]
    )

    _scan(sync_session, project, event_type, fields, ["prod_monthly", "prod_annual"])

    assert _drifts(sync_session, project) == []


def test_a_token_inside_other_text_is_not_read_as_the_variable(sync_session: Session) -> None:
    project, event_type, fields, _event, _variable = _seed(
        sync_session, authored_value="promo_${product_id}", allowed=["prod_monthly"]
    )

    _scan(sync_session, project, event_type, fields, ["prod_monthly", "prod_weekly"])

    assert _drifts(sync_session, project) == []


def test_no_documented_list_means_no_contract(sync_session: Session) -> None:
    project, event_type, fields, _event, _variable = _seed(
        sync_session, authored_value="${product_id}", allowed=[]
    )

    _scan(sync_session, project, event_type, fields, ["prod_monthly", "prod_weekly"])

    assert _drifts(sync_session, project) == []


def test_the_check_writes_no_variable_context(sync_session: Session) -> None:
    """Drift only: the authored field's contexts stay the variable detector's record."""
    project, event_type, fields, _event, _variable = _seed(
        sync_session, authored_value="${product_id}", allowed=["prod_monthly"]
    )

    _scan(sync_session, project, event_type, fields, ["prod_monthly", "prod_weekly"])

    assert sync_session.execute(select(VariableValue)).scalars().all() == []


def test_a_rescan_refreshes_the_same_row(sync_session: Session) -> None:
    project, event_type, fields, _event, _variable = _seed(
        sync_session, authored_value="${product_id}", allowed=["prod_monthly"]
    )

    _scan(sync_session, project, event_type, fields, ["prod_monthly", "prod_weekly"])
    _scan(sync_session, project, event_type, fields, ["prod_monthly", "prod_weekly", "prod_daily"])

    (drift,) = _drifts(sync_session, project)
    assert sorted(drift.observed_values) == ["prod_daily", "prod_weekly"]


def test_an_excluded_variable_is_not_judged(sync_session: Session) -> None:
    project, event_type, fields, _event, variable = _seed(
        sync_session, authored_value="${product_id}", allowed=["prod_monthly"]
    )
    variable.excluded_from_scans = True
    sync_session.commit()

    _scan(sync_session, project, event_type, fields, ["prod_monthly", "prod_weekly"])

    assert _drifts(sync_session, project) == []


@pytest.mark.parametrize(
    ("field_type", "variable_type", "allowed", "observed", "novel"),
    [
        # A ``numeric(10,2)`` arrives as ``10.00``; the author wrote ``10``.
        ("number", "string", ["10", "25"], ["10.00", "25", "30.50"], ["30.5"]),
        # A PostgreSQL boolean arrives as ``True``; the author wrote ``true``.
        ("boolean", "string", ["true", "false"], ["True", "False"], []),
        # A text field carrying a number property compares as the property says.
        ("string", "number", ["1"], ["1.0", "2"], ["2"]),
    ],
)
def test_a_typed_field_compares_values_not_spellings(
    sync_session: Session,
    field_type: str,
    variable_type: str,
    allowed: list[str],
    observed: list[str],
    novel: list[str],
) -> None:
    project, event_type, fields, _event, variable = _seed(
        sync_session, authored_value="${product_id}", allowed=allowed
    )
    fields["product_id"].field_type = field_type
    variable.variable_type = variable_type
    sync_session.commit()

    _scan(sync_session, project, event_type, fields, observed)

    assert [drift.observed_values for drift in _drifts(sync_session, project)] == (
        [novel] if novel else []
    )


def test_a_sensitive_field_is_never_copied_into_a_drift(sync_session: Session) -> None:
    """A drift stores and alerts the novel values, which here are the PII itself."""
    project, event_type, fields, _event, _variable = _seed(
        sync_session, authored_value="${product_id}", allowed=["prod_monthly"]
    )
    fields["product_id"].sensitivity = "pii"
    sync_session.commit()

    _scan(sync_session, project, event_type, fields, ["prod_monthly", "jane@example.com"])

    assert _drifts(sync_session, project) == []


@pytest.mark.parametrize(("sensitivity", "drifts"), [("none", 1), ("pii", 0)])
def test_the_planners_observations_skip_a_sensitive_field_too(
    sync_session: Session, sensitivity: str, drifts: int
) -> None:
    """Above the threshold the evidence is the planner's, and the same rule holds.

    The non-sensitive case is the control: the planner's own contexts do reach
    the drift detector, so the sensitive one is held back, not merely unseen.
    """
    project, event_type, fields, _event, _variable = _seed(
        sync_session, authored_value="${product_id}", allowed=["prod_monthly"]
    )
    fields["product_id"].sensitivity = sensitivity
    sync_session.commit()

    _scan(
        sync_session,
        project,
        event_type,
        fields,
        ["prod_monthly", "prod_annual", "jane@example.com"],
        threshold=2,
    )

    assert len(_drifts(sync_session, project)) == drifts


@pytest.mark.parametrize(
    ("value", "canonical"),
    [
        ("10.00", "10"),
        ("-0.50", "-0.5"),
        ("0e999999", "0"),
        # Too large or too small to write out: kept as given, never expanded
        # into a million digits or an error.
        ("1e999999999", "1e999999999"),
        ("-1e-99999999999999999999", "-1e-99999999999999999999"),
        ("1e101", "1e101"),
        ("NaN", "NaN"),
        ("abc", "abc"),
    ],
)
def test_canonical_number_spelling(value: str, canonical: str) -> None:
    assert canonical_value(value, "number") == canonical


def _two_event_analysis(rows: list[tuple[str, str]], *, threshold: int) -> BreakdownAnalysis:
    """Two events sharing one column whose cardinality decides low vs high."""
    event_names = sorted({name for name, _ in rows})
    products = sorted({value for _, value in rows})
    return BreakdownAnalysis(
        results={
            "event_name": CardinalityResult(
                column=ColumnInfo("event_name", "String"),
                count=len(event_names),
                is_low=True,
                sample_values=event_names,
            ),
            "product_id": CardinalityResult(
                column=ColumnInfo("product_id", "String"),
                count=len(products),
                is_low=len(products) <= threshold,
                sample_values=products,
            ),
        },
        rows=[tuple(row) for row in rows],
        reg_names=["event_name", "product_id"],
        json_names=[],
    )


def _seed_two_events(
    session: Session,
    *,
    allowed: list[str],
    override_a: list[str] | None = None,
    override_b: list[str] | None = None,
) -> tuple[Project, EventType, dict[str, FieldDefinition], Event, Event, Variable]:
    project = Project(id=uuid.uuid4(), name="Shop", slug=f"shop-{uuid.uuid4().hex[:6]}")
    session.add(project)
    session.flush()
    event_type = EventType(
        id=uuid.uuid4(),
        project_id=project.id,
        name="purchase",
        display_name="Purchase",
        description="",
    )
    session.add(event_type)
    session.flush()
    fields = {
        name: FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=event_type.id,
            name=name,
            display_name=name,
            field_type="string",
            order=order,
        )
        for order, name in enumerate(("event_name", "product_id"))
    }
    session.add_all(fields.values())
    variable = Variable(
        id=uuid.uuid4(),
        project_id=project.id,
        name="product_id",
        variable_type="string",
        description="",
        allowed_values=list(allowed),
    )
    event_a = Event(
        id=uuid.uuid4(),
        project_id=project.id,
        event_type_id=event_type.id,
        name="Checkout",
        source_name="Checkout",
        description="",
        order=0,
        status="live",
    )
    event_b = Event(
        id=uuid.uuid4(),
        project_id=project.id,
        event_type_id=event_type.id,
        name="Browse",
        source_name="Browse",
        description="",
        order=1,
        status="live",
    )
    session.add_all([variable, event_a, event_b])
    session.flush()
    for event in (event_a, event_b):
        session.add_all(
            [
                EventFieldValue(
                    id=uuid.uuid4(),
                    event_id=event.id,
                    field_definition_id=fields["event_name"].id,
                    value=event.name,
                    is_authored=True,
                ),
                EventFieldValue(
                    id=uuid.uuid4(),
                    event_id=event.id,
                    field_definition_id=fields["product_id"].id,
                    value="${product_id}",
                    is_authored=True,
                ),
            ]
        )
    for event, values in ((event_a, override_a), (event_b, override_b)):
        if values is not None:
            session.add(
                VariableEventValueOverride(
                    id=uuid.uuid4(),
                    project_id=project.id,
                    branch_id=variable.branch_id,
                    variable_id=variable.id,
                    event_id=event.id,
                    values=list(values),
                )
            )
    session.commit()
    return project, event_type, fields, event_a, event_b, variable


def test_per_event_override_ignores_other_events_values_on_high_cardinality_column(
    sync_session: Session,
) -> None:
    """Column-wide samples cannot prove a narrow per-event override drifted."""
    project, event_type, fields, event_a, event_b, _variable = _seed_two_events(
        sync_session,
        allowed=["a", "b", "c"],
        override_a=["a"],
    )

    generate_events(
        sync_session,
        project.id,
        event_type.id,
        _two_event_analysis(
            [("Checkout", "a"), ("Browse", "b"), ("Browse", "c")],
            threshold=2,
        ),
        fields,
        cardinality_threshold=2,
        event_name_format="{event_name}",
    )
    sync_session.commit()

    assert _drifts(sync_session, project) == []

    # A value outside the variable's global list still drifts against column-wide samples,
    # and reports only that column-wide undocumented value (not Browse's "b"/"c").
    generate_events(
        sync_session,
        project.id,
        event_type.id,
        _two_event_analysis(
            [("Checkout", "a"), ("Browse", "b"), ("Browse", "c"), ("Browse", "z")],
            threshold=2,
        ),
        fields,
        cardinality_threshold=2,
        event_name_format="{event_name}",
    )
    sync_session.commit()

    drifts = {drift.event_id: drift.observed_values for drift in _drifts(sync_session, project)}
    assert drifts == {event_a.id: ["z"], event_b.id: ["z"]}


def test_per_event_override_without_global_list_raises_no_drift_on_column_samples(
    sync_session: Session,
) -> None:
    project, event_type, fields, _event_a, _event_b, _variable = _seed_two_events(
        sync_session,
        allowed=[],
        override_a=["a"],
    )

    generate_events(
        sync_session,
        project.id,
        event_type.id,
        _two_event_analysis(
            [("Checkout", "a"), ("Browse", "b"), ("Browse", "c")],
            threshold=2,
        ),
        fields,
        cardinality_threshold=2,
        event_name_format="{event_name}",
    )
    sync_session.commit()

    assert _drifts(sync_session, project) == []


def test_wider_per_event_override_does_not_drift_against_column_samples(
    sync_session: Session,
) -> None:
    """A value only one event's list documents is no drift on the other events."""
    project, event_type, fields, _event_a, _event_b, _variable = _seed_two_events(
        sync_session,
        allowed=["a", "b"],
        override_a=["a", "b", "legacy"],
    )

    generate_events(
        sync_session,
        project.id,
        event_type.id,
        _two_event_analysis(
            [("Checkout", "legacy"), ("Browse", "a"), ("Browse", "b")],
            threshold=2,
        ),
        fields,
        cardinality_threshold=2,
        event_name_format="{event_name}",
    )
    sync_session.commit()

    drifts = {drift.event_id: drift.observed_values for drift in _drifts(sync_session, project)}
    assert drifts == {}


def test_per_event_override_still_checks_per_event_authored_token_observations(
    sync_session: Session,
) -> None:
    """Low-cardinality authored-token values belong to each event and enforce overrides."""
    project, event_type, fields, event_a, event_b, _variable = _seed_two_events(
        sync_session,
        allowed=["prod_a", "prod_b"],
        override_a=["prod_a"],
        override_b=["prod_b"],
    )

    generate_events(
        sync_session,
        project.id,
        event_type.id,
        _two_event_analysis(
            [("Checkout", "prod_a"), ("Checkout", "prod_b"), ("Browse", "prod_b")],
            threshold=100,
        ),
        fields,
        cardinality_threshold=100,
        event_name_format="{event_name}",
    )
    sync_session.commit()

    drifts = {drift.event_id: drift.observed_values for drift in _drifts(sync_session, project)}
    assert drifts == {event_a.id: ["prod_b"]}
    assert event_b.id not in drifts


def test_per_event_override_ignores_config_wide_json_path_samples(
    sync_session: Session,
) -> None:
    project = Project(id=uuid.uuid4(), name="Json", slug=f"json-{uuid.uuid4().hex[:6]}")
    sync_session.add(project)
    sync_session.flush()
    event_type = EventType(
        id=uuid.uuid4(),
        project_id=project.id,
        name="track",
        display_name="Track",
        description="",
    )
    sync_session.add(event_type)
    sync_session.flush()
    fields = {
        "event_name": FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=event_type.id,
            name="event_name",
            display_name="event_name",
            field_type="string",
            order=0,
        ),
        "props": FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=event_type.id,
            name="props",
            display_name="props",
            field_type="json",
            order=1,
        ),
    }
    sync_session.add_all(fields.values())
    variable = Variable(
        id=uuid.uuid4(),
        project_id=project.id,
        name="tier",
        source_name="props.tier",
        bindings=["props.tier"],
        variable_type="string",
        description="",
        allowed_values=["free", "pro"],
    )
    event_a = Event(
        id=uuid.uuid4(),
        project_id=project.id,
        event_type_id=event_type.id,
        name="Upgrade",
        source_name="Upgrade",
        description="",
        order=0,
        status="live",
    )
    sync_session.add_all([variable, event_a])
    sync_session.flush()
    sync_session.add(
        VariableEventValueOverride(
            id=uuid.uuid4(),
            project_id=project.id,
            branch_id=variable.branch_id,
            variable_id=variable.id,
            event_id=event_a.id,
            values=["pro"],
        )
    )
    sync_session.commit()

    analysis = BreakdownAnalysis(
        results={
            "event_name": CardinalityResult(
                column=ColumnInfo("event_name", "String"),
                count=2,
                is_low=True,
                sample_values=["Signup", "Upgrade"],
            ),
            "props": CardinalityResult(
                column=ColumnInfo("props", "JSON"),
                count=1,
                is_low=True,
                json_path_combos=[("tier",)],
            ),
        },
        rows=[("Upgrade", ["tier"]), ("Signup", ["tier"])],
        reg_names=["event_name"],
        json_names=["props"],
    )

    generate_events(
        sync_session,
        project.id,
        event_type.id,
        analysis,
        fields,
        cardinality_threshold=100,
        event_name_format="{event_name}",
        json_path_samples={"props": {"tier": ["free", "pro"]}},
    )
    sync_session.commit()

    assert _drifts(sync_session, project) == []


def test_a_value_missing_from_one_scan_keeps_the_drift_and_its_id(sync_session: Session) -> None:
    """The alert scope is the row id, so a recreated row would skip the cooldown."""
    project, event_type, fields, _event, _variable = _seed(
        sync_session, authored_value="${product_id}", allowed=["a", "b"]
    )
    ids = set()
    for products in (["a", "weekly"], ["a"], ["a", "weekly"]):
        _scan(sync_session, project, event_type, fields, products)
        [drift] = _drifts(sync_session, project)
        ids.add(drift.id)
        assert drift.observed_values == ["weekly"]
    assert len(ids) == 1


def test_a_column_sample_does_not_settle_a_drift_of_a_narrower_list(sync_session: Session) -> None:
    """Once the column turns high-cardinality, no scan can say the event stopped sending it."""
    project, event_type, fields, event_a, _event_b, _variable = _seed_two_events(
        sync_session, allowed=["a", "b", "c"], override_a=["a"]
    )
    rows = [("Checkout", "a"), ("Checkout", "b"), ("Browse", "b")]
    ids = set()
    for scanned in (rows, [*rows, ("Browse", "c")]):
        generate_events(
            sync_session,
            project.id,
            event_type.id,
            _two_event_analysis(scanned, threshold=2),
            fields,
            cardinality_threshold=2,
            event_name_format="{event_name}",
        )
        sync_session.commit()
        [drift] = _drifts(sync_session, project)
        assert (drift.event_id, drift.observed_values) == (event_a.id, ["b"])
        ids.add(drift.id)
    assert len(ids) == 1


@pytest.mark.parametrize(
    ("allowed", "override", "stored", "row", "stays"),
    [
        (["a", "b"], None, ["b"], {}, False),
        ([], None, ["b"], {}, False),
        (["a"], ["a", "b"], ["b"], {}, False),
        (["a"], None, ["b"], {}, True),
        (["a", "b"], ["a"], ["b"], {}, True),
        (["a", "b"], None, ["b", "z"], {}, True),
        (["a", "b"], None, ["b"], {"resolution_note": "asked the team"}, True),
        (["a", "b"], None, ["b"], {"status": "false_positive"}, True),
        (["a", "b"], None, ["b"], {"status": "snoozed"}, True),
    ],
)
@pytest.mark.parametrize("seen", [["a"], []])
@pytest.mark.parametrize("per_event", [True, False])
def test_an_open_drift_settles_only_when_its_values_become_documented(
    sync_session: Session,
    allowed: list[str],
    override: list[str] | None,
    stored: list[str],
    row: dict[str, str],
    stays: bool,
    seen: list[str],
    per_event: bool,
) -> None:
    project, _event_type, fields, event, _other, variable = _seed_two_events(
        sync_session, allowed=allowed, override_a=override
    )
    sync_session.add(
        VariableValueDrift(
            id=uuid.uuid4(),
            project_id=project.id,
            variable_id=variable.id,
            event_id=event.id,
            observed_values=stored,
            **{"status": "open", **row},
        )
    )
    sync_session.commit()

    detect_variable_value_drifts(
        sync_session,
        project_id=project.id,
        branch_id=variable.branch_id,
        scan_config_id=None,
        contexts={
            (variable.id, event.id, fields["product_id"].id): ContextFacts(
                source_column="product_id",
                value_kind="low",
                observed_count=len(seen),
                values=seen,
                per_event=per_event,
            )
        },
    )
    sync_session.commit()

    assert bool(_drifts(sync_session, project)) is stays


def _false_drift_migration() -> ModuleType:
    path = (
        Path(__file__).resolve().parents[3]
        / "alembic"
        / "versions"
        / "b5e7c9a1d3f6_drop_false_value_drifts.py"
    )
    spec = importlib.util.spec_from_file_location("_false_value_drifts", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("allowed", "sample", "observed", "status", "stays"),
    [
        (["a", "b", "c"], ["a", "b", "c"], ["b", "c"], "open", False),
        # Another event's list documents it.
        (["a"], ["a", "legacy"], ["legacy"], "open", False),
        ([], ["b", "c"], ["b"], "open", False),
        (["a", "b", "c"], ["a", "z"], ["z"], "open", True),
        # Read for the event alone: no mixed sample holds the value.
        (["a", "b", "c"], None, ["b"], "open", True),
        (["a", "b", "c"], ["a", "b", "c"], ["b"], "false_positive", True),
    ],
)
def test_the_migration_drops_only_rows_a_mixed_sample_raised(
    sync_session: Session,
    allowed: list[str],
    sample: list[str] | None,
    observed: list[str],
    status: str,
    stays: bool,
) -> None:
    project, _event_type, fields, event, _other, variable = _seed_two_events(
        sync_session, allowed=allowed, override_a=["a"], override_b=["a", "legacy"]
    )
    if sample is not None:
        sync_session.add(
            VariableValue(
                id=uuid.uuid4(),
                project_id=project.id,
                branch_id=variable.branch_id,
                variable_id=variable.id,
                event_id=event.id,
                field_definition_id=fields["product_id"].id,
                source_column="product_id",
                value_kind="high",
                observed_count=len(sample),
                values=sample,
            )
        )
    sync_session.add(
        VariableValueDrift(
            id=uuid.uuid4(),
            project_id=project.id,
            variable_id=variable.id,
            event_id=event.id,
            observed_values=observed,
            status=status,
        )
    )
    sync_session.commit()

    with Operations.context(MigrationContext.configure(sync_session.connection())):
        _false_drift_migration().upgrade()
    sync_session.commit()

    assert bool(_drifts(sync_session, project)) is stays
