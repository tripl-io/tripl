"""The scheduled catalog sync treats a grouped scan and a single-type scan alike,
and types a JSON-path variable without overruling a person."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.base import ColumnInfo
from tripl.core.analyzers._event_generator_variables import SCAN_PROVENANCE_DESCRIPTION
from tripl.core.analyzers.event_generator import GenerationResult
from tripl.core.errors import CollectionError
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.scan_config import ScanConfig
from tripl.models.variable import Variable
from tripl.models.variable_value import VariableValue
from tripl.tests._metrics_world import _create_scan_config
from tripl.worker.tasks.metrics import catalog_sync
from tripl.worker.tasks.metrics.schema_drift import FieldContractOutcome

_WINDOW = (datetime(2026, 1, 1, 10, tzinfo=UTC), datetime(2026, 1, 1, 11, tzinfo=UTC))


class _Analysis:
    def __init__(self, *, row_limit_reached: bool = False) -> None:
        self.row_limit_reached = row_limit_reached
        self.results: dict[str, object] = {}


class _Adapter:
    json_path_samples_are_text = True

    def get_json_path_samples(self, *args: object, **kwargs: object) -> dict[str, Any]:
        return {}


def _sync(session: Session, config: ScanConfig, adapter: Any = None, **overrides: Any) -> Any:
    return catalog_sync.sync_catalog(
        session,
        adapter=adapter or _Adapter(),
        config=config,
        columns=[ColumnInfo("action", "String"), ColumnInfo("payload", "JSON")],
        skip_cols=set(),
        json_value_path_map={},
        scan_row_limit=7,
        metrics_row_limit=9,
        time_from_dt=_WINDOW[0],
        time_to_dt=_WINDOW[1],
        catalog_scan_window=_WINDOW,
        is_replay=False,
        **overrides,
    )


def _config(session: Session, shape: str) -> ScanConfig:
    config = _create_scan_config(session, with_event_type=shape == "single")
    if shape == "grouped":
        config.event_type_column = "kind"
        session.commit()
    return config


def _stub(monkeypatch: pytest.MonkeyPatch, *, row_limit_reached: bool = False) -> None:
    analysis = _Analysis(row_limit_reached=row_limit_reached)
    monkeypatch.setattr(catalog_sync, "analyze_cardinality", lambda *a, **k: analysis)
    monkeypatch.setattr(
        catalog_sync,
        "analyze_cardinality_grouped",
        lambda *a, **k: (["home", "search"], {"home": analysis, "search": analysis}),
    )


@pytest.mark.parametrize("shape", ["single", "grouped"])
def test_every_event_type_gets_drift_contracts_and_generation(
    sync_session: Session, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    config = _config(sync_session, shape)
    _stub(monkeypatch)
    steps: list[tuple[str, object]] = []
    generated: list[dict[str, object]] = []

    def drift(*args: object, existing_event_type: EventType | None, **kwargs: object) -> None:
        steps.append(("drift", existing_event_type and existing_event_type.name))

    def contracts(*args: object, group_value: str | None, **kwargs: object) -> Any:
        steps.append(("contracts", group_value))
        return FieldContractOutcome(violations_detected=1, checks_failed=2, expectations_skipped=3)

    def generate(*args: Any, **kwargs: object) -> GenerationResult:
        event_type = sync_session.get_one(EventType, args[2])
        steps.append(("generate", event_type.name))
        assert set(args[4]) == {fd.name for fd in event_type.field_definitions}
        generated.append(kwargs)
        return GenerationResult(events_created=1)

    monkeypatch.setattr(catalog_sync, "_detect_event_type_drift", drift)
    monkeypatch.setattr(catalog_sync, "_detect_field_contract_violations", contracts)
    monkeypatch.setattr(catalog_sync, "generate_events", generate)

    out = _sync(sync_session, config, record_field_observations=False)

    if shape == "single":
        types = 1
        assert steps == [("drift", "structured"), ("contracts", None), ("generate", "structured")]
        assert out.single_result is not None and out.gen_results == {}
    else:
        types = 2
        # Drift sees the plan as it was: neither group had an event type yet.
        assert steps == [
            step
            for name in ("home", "search")
            for step in (("drift", None), ("contracts", name), ("generate", name))
        ]
        assert out.single_result is None and list(out.gen_results) == ["home", "search"]
    assert (
        out.contract_violations_detected,
        out.contract_checks_failed,
        out.contract_expectations_skipped,
    ) == (types, 2 * types, 3 * types)
    for kwargs in generated:
        assert kwargs["scan_config_id"] == config.id
        assert kwargs["record_observations"] is False
        assert kwargs["event_type_column"] == config.event_type_column


@pytest.mark.parametrize(
    ("shape", "message"),
    [
        ("single", "The scan query reached the configured row limit (7)"),
        ("grouped", "Grouped scan query reached configured row limit (7)"),
    ],
)
def test_a_truncated_scan_names_the_limit_to_raise(
    sync_session: Session, monkeypatch: pytest.MonkeyPatch, shape: str, message: str
) -> None:
    config = _config(sync_session, shape)
    _stub(monkeypatch, row_limit_reached=True)

    with pytest.raises(CollectionError) as excinfo:
        _sync(sync_session, config)

    assert str(excinfo.value) == (f"{message}; increase scan_row_limit to avoid partial generation")


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        ({}, "number"),
        ({"variable_type": "boolean"}, "boolean"),
        ({"description": "Seats bought"}, "string"),
        ({"excluded_from_scans": True}, "string"),
    ],
    ids=["untouched", "typed", "described", "excluded"],
)
def test_an_edit_made_while_the_warehouse_answers_is_not_typed_over(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    edit: dict[str, object],
    expected: str,
) -> None:
    with sync_session_factory() as session:
        config = _config(session, "single")
        assert config.event_type_id is not None
        field = FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=config.event_type_id,
            name="payload",
            display_name="Payload",
            field_type="json",
        )
        event = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=config.event_type_id,
            name="Signup",
            description="",
        )
        seats = Variable(
            id=uuid.uuid4(),
            project_id=config.project_id,
            name="seats",
            source_name="payload.seats",
            description=SCAN_PROVENANCE_DESCRIPTION,
            variable_type="string",
        )
        session.add_all([field, event, seats])
        session.flush()
        session.add(
            VariableValue(
                id=uuid.uuid4(),
                project_id=config.project_id,
                variable_id=seats.id,
                event_id=event.id,
                field_definition_id=field.id,
                source_column="payload",
                value_kind="high",
                observed_count=0,
                values=[],
            )
        )
        session.commit()
        seats_id = seats.id

        class _EditingAdapter(_Adapter):
            def get_json_path_samples(self, *args: object, **kwargs: object) -> dict[str, Any]:
                if edit:
                    with sync_session_factory() as other:
                        row = other.get_one(Variable, seats_id)
                        for name, value in edit.items():
                            setattr(row, name, value)
                        other.commit()
                return {"payload": {"seats": ["3", "4"]}}

        _stub(monkeypatch)
        monkeypatch.setattr(catalog_sync, "generate_events", lambda *a, **k: GenerationResult())
        _sync(session, config, _EditingAdapter())
        session.commit()

    with sync_session_factory() as session:
        stored = session.execute(select(Variable).where(Variable.id == seats_id)).scalar_one()
        assert stored.variable_type == expected
