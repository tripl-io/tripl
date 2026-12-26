"""One fold and one in-place sync keep the stored variable contexts."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.analyzers._event_generator_variables import (
    VARIABLE_VALUE_SAMPLE_LIMIT,
    ContextFacts,
    sync_variable_contexts,
)
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.project import Project
from tripl.models.variable import Variable
from tripl.models.variable_value import VariableValue

CAP = VARIABLE_VALUE_SAMPLE_LIMIT


def _values(count: int, prefix: str = "v") -> list[str]:
    return [f"{prefix}{i:03d}" for i in range(count)]


def _facts(
    kind: str, values: list[str], *, count: int | None = None, rate: float | None = None
) -> ContextFacts:
    return ContextFacts(
        source_column="screen",
        value_kind=kind,
        observed_count=len(values) if count is None else count,
        values=values,
        presence_rate=rate,
    )


@pytest.mark.parametrize(
    ("stored", "other", "threshold", "as_rescan", "as_peer"),
    [
        pytest.param(
            _facts("low", _values(18)),
            _facts("high", _values(3, "w")),
            100,
            ("low", 21, 21),
            ("high", 21, CAP),
            id="a-sampled-high-over-an-enumeration",
        ),
        pytest.param(
            _facts("low", _values(18)),
            _facts("low", _values(3, "w")),
            20,
            ("high", 21, CAP),
            ("high", 21, CAP),
            id="the-union-crosses-the-threshold",
        ),
        pytest.param(
            _facts("low", _values(30)),
            _facts("high", []),
            100,
            ("low", 30, 30),
            ("high", 30, CAP),
            id="nothing-observed-over-an-enumeration",
        ),
        pytest.param(
            _facts("low", _values(30)),
            _facts("high", []),
            20,
            ("low", 30, 30),
            ("high", 30, CAP),
            id="nothing-observed-after-the-threshold-dropped",
        ),
        pytest.param(
            _facts("high", _values(CAP), count=500),
            _facts("low", _values(2, "w")),
            100,
            ("high", 500, CAP),
            ("high", 500, CAP),
            id="a-low-window-over-a-sample",
        ),
        pytest.param(
            _facts("low", []),
            _facts("high", _values(2)),
            100,
            ("high", 2, 2),
            ("high", 2, 2),
            id="a-first-observation",
        ),
        pytest.param(
            _facts("low", _values(5)),
            _facts("low", _values(5), count=9),
            100,
            ("low", 9, 5),
            ("low", 9, 5),
            id="the-larger-count-is-kept",
        ),
    ],
)
def test_fold_decides_kind_count_and_values(
    stored: ContextFacts,
    other: ContextFacts,
    threshold: int,
    as_rescan: tuple[str, int, int],
    as_peer: tuple[str, int, int],
) -> None:
    for rescan, expected in ((True, as_rescan), (False, as_peer)):
        folded = stored.fold(other, cardinality_threshold=threshold, rescan=rescan)
        assert (folded.value_kind, folded.observed_count, len(folded.values)) == expected
        # Stored values lead, so the list a reader sees does not reorder.
        union = [*stored.values, *(v for v in other.values if v not in stored.values)]
        assert folded.values == union[: len(folded.values)]


@pytest.mark.parametrize(
    ("stored", "other", "as_rescan", "as_peer"),
    [(None, None, None, None), (0.9, None, 0.9, 0.9), (None, 0.4, 0.4, 0.4), (0.9, 0.4, 0.4, 0.9)],
)
def test_a_rescan_takes_the_new_rate_and_two_contexts_keep_the_higher(
    stored: float | None, other: float | None, as_rescan: float | None, as_peer: float | None
) -> None:
    left, right = _facts("high", [], rate=stored), _facts("high", [], rate=other)
    assert left.fold(right, cardinality_threshold=100, rescan=True).presence_rate == as_rescan
    assert left.fold(right, cardinality_threshold=100).presence_rate == as_peer


def test_sync_updates_in_place_and_drops_only_what_a_rewrite_invalidated(
    sync_session: Session,
) -> None:
    project = Project(id=uuid.uuid4(), name="Sync", slug="sync", description="")
    sync_session.add(project)
    sync_session.flush()
    event_type = EventType(id=uuid.uuid4(), project_id=project.id, name="tap", display_name="Tap")
    sync_session.add(event_type)
    names = ("grown", "same", "restored", "stale", "excluded", "untouched", "added", "empty")
    variables = {
        name: Variable(
            id=uuid.uuid4(),
            project_id=project.id,
            name=name,
            variable_type="string",
            excluded_from_scans=name == "excluded",
        )
        for name in names
    }
    sync_session.add_all(variables.values())
    sync_session.flush()
    rewritten, kept = (
        FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=event_type.id,
            name=name,
            display_name=name,
            field_type="string",
        )
        for name in ("rewritten", "kept")
    )
    event = Event(id=uuid.uuid4(), project_id=project.id, event_type_id=event_type.id, name="E")
    sync_session.add_all([rewritten, kept, event])
    sync_session.flush()
    stored = {
        name: VariableValue(
            id=uuid.uuid4(),
            project_id=project.id,
            variable_id=variables[name].id,
            event_id=event.id,
            field_definition_id=(kept if name == "untouched" else rewritten).id,
            source_column="old",
            value_kind="low",
            observed_count=1,
            values=["a"],
        )
        for name in ("grown", "same", "restored", "stale", "excluded", "untouched")
    }
    sync_session.add_all(stored.values())
    sync_session.commit()
    ids = {name: row.id for name, row in stored.items()}

    contexts = {
        (variables[name].id, event.id, rewritten.id): _facts("high", values)
        for name, values in {
            "grown": ["b"],
            "same": ["a"],
            "restored": [],
            "added": ["x"],
            "empty": [],
        }.items()
    }
    written = sync_variable_contexts(
        sync_session,
        project_id=project.id,
        branch_id=None,
        contexts=contexts,
        rewritten_fields={(event.id, rewritten.id)},
        excluded_variable_ids={variables["excluded"].id},
        cardinality_threshold=100,
    )
    sync_session.commit()
    sync_session.expire_all()

    by_variable = {variable.id: name for name, variable in variables.items()}
    rows = {
        by_variable[row.variable_id]: row
        for row in sync_session.execute(select(VariableValue)).scalars()
    }
    assert set(rows) == set(names) - {"stale"}
    # A stored row keeps its identity; only the two new contexts are inserts.
    assert {name: rows[name].id for name in ids if name != "stale"} == {
        name: row_id for name, row_id in ids.items() if name != "stale"
    }
    assert {name: row.values for name, row in rows.items()} == {
        "grown": ["a", "b"],
        "same": ["a"],
        "restored": ["a"],
        "excluded": ["a"],
        "untouched": ["a"],
        "added": ["x"],
        "empty": [],
    }
    assert rows["grown"].source_column == "screen"
    assert rows["untouched"].source_column == "old"
    # Only "grown" and "added" show a reader something new.
    assert written == 2
    # What the drift detectors read next is the folded list, not the window.
    assert contexts[(variables["restored"].id, event.id, rewritten.id)].values == ["a"]
