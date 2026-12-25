"""``core.bulk_rows``: one upsert and one delete shape for every dialect and table."""

from __future__ import annotations

import ast
import uuid
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import func
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Session

import tripl.worker
from tripl.core.bulk_rows import MAX_BIND_PARAMS, Excluded, delete_keys, delete_window, upsert
from tripl.models.event_metric import EventMetric
from tripl.models.metric_value import MetricValue

_BUCKET = datetime(2026, 1, 1, 10)


class _RecordingSession:
    def __init__(self, dialect: Dialect) -> None:
        self.dialect = dialect
        self.bind = SimpleNamespace(dialect=dialect)
        self.statements: list[Any] = []
        self.batches: list[list[dict[str, Any]]] = []

    def execute(
        self, statement: Any, params: list[dict[str, Any]] | None = None
    ) -> SimpleNamespace:
        self.statements.append(statement)
        if params is not None:
            self.batches.append(params)
        return SimpleNamespace(rowcount=7)

    def param_counts(self) -> list[int]:
        return [
            len(
                statement.compile(
                    dialect=self.dialect, compile_kwargs={"render_postcompile": True}
                ).params
            )
            for statement in self.statements
        ]


def _postgres() -> _RecordingSession:
    return _RecordingSession(postgresql.dialect(paramstyle="pyformat"))


def _rows(count: int) -> list[dict[str, Any]]:
    return [
        {
            "id": uuid.uuid4(),
            "metric_definition_id": uuid.uuid4(),
            "scan_config_id": None,
            "bucket": _BUCKET,
            "value": float(index),
        }
        for index in range(count)
    ]


def _keep_stored_scan(excluded: Excluded) -> dict[str, Any]:
    return {"scan_config_id": func.coalesce(excluded.scan_config_id, MetricValue.scan_config_id)}


@pytest.mark.parametrize("executemany", [False, True])
@pytest.mark.parametrize("partial_index", [False, True])
@pytest.mark.parametrize(
    ("update", "assignment"),
    [
        (["value"], "value = excluded.value"),
        (
            _keep_stored_scan,
            "scan_config_id = coalesce(excluded.scan_config_id, metric_values.scan_config_id)",
        ),
    ],
)
def test_both_dialects_resolve_a_conflict_with_the_same_clause(
    update: Sequence[str] | Callable[[Excluded], dict[str, Any]],
    assignment: str,
    partial_index: bool,
    executemany: bool,
) -> None:
    clauses = []
    for dialect in (postgresql.dialect(), sqlite.dialect()):
        session = _RecordingSession(dialect)
        upsert(
            cast(Session, session),
            MetricValue,
            _rows(2),
            keys=["metric_definition_id", "bucket"],
            update=update,
            index_where=MetricValue.scan_config_id.is_(None) if partial_index else None,
            executemany=executemany,
        )
        (statement,) = session.statements
        clauses.append(" ".join(str(statement.compile(dialect=dialect)).split("ON CONFLICT")[1:]))

    predicate = "WHERE scan_config_id IS NULL " if partial_index else ""
    expected = f" (metric_definition_id, bucket) {predicate}DO UPDATE SET {assignment}"
    assert clauses == [expected, expected]


def test_upsert_batches_stay_under_the_bind_ceiling_and_lose_no_row() -> None:
    session = _postgres()
    rows = _rows(2 * MAX_BIND_PARAMS // 5 + 1)

    upsert(cast(Session, session), MetricValue, rows, keys=["bucket"], update=["value"])

    counts = session.param_counts()
    assert counts == [MAX_BIND_PARAMS, MAX_BIND_PARAMS, 5]


def test_executemany_sends_the_rows_as_parameters() -> None:
    session = _postgres()
    rows = _rows(MAX_BIND_PARAMS // 5 + 1)

    upsert(
        cast(Session, session),
        MetricValue,
        rows,
        keys=["bucket"],
        update=["value"],
        executemany=True,
    )

    assert [len(batch) for batch in session.batches] == [MAX_BIND_PARAMS // 5, 1]
    assert [row for batch in session.batches for row in batch] == rows


@pytest.mark.parametrize("width", [1, 2, 3])
@pytest.mark.parametrize("scoped", [False, True])
def test_delete_keys_batches_stay_under_the_bind_ceiling_and_lose_no_key(
    width: int, scoped: bool
) -> None:
    session = _postgres()
    columns = [EventMetric.event_id, EventMetric.bucket, EventMetric.count][:width]
    keys = [(uuid.uuid4(), _BUCKET, index)[:width] for index in range(40_000)]
    where = [EventMetric.scan_config_id == uuid.uuid4()] if scoped else []

    deleted = delete_keys(cast(Session, session), EventMetric, columns, keys, *where)

    counts = session.param_counts()
    assert len(counts) > 1
    assert max(counts) <= MAX_BIND_PARAMS
    assert sum(counts) == width * len(keys) + len(where) * len(counts)
    assert deleted == 7 * len(counts)


def test_empty_input_runs_no_statement() -> None:
    session = _postgres()

    upsert(cast(Session, session), MetricValue, [], keys=["bucket"], update=["value"])
    deleted = delete_keys(cast(Session, session), EventMetric, [EventMetric.event_id], [])

    assert session.statements == []
    assert deleted == 0


def test_delete_window_is_half_open_and_keeps_the_extra_filters() -> None:
    session = _postgres()

    deleted = delete_window(
        cast(Session, session), EventMetric, _BUCKET, _BUCKET, EventMetric.event_id.is_(None)
    )

    where = str(session.statements[0]).split("WHERE ")[1]
    assert where == (
        "event_metrics.bucket >= :bucket_1 AND event_metrics.bucket < :bucket_2 "
        "AND event_metrics.event_id IS NULL"
    )
    assert deleted == 7


def test_no_worker_module_writes_an_insert_per_dialect() -> None:
    """A statement the tests run on SQLite has to be the one production runs."""
    dialect_modules = {"sqlalchemy.dialects.sqlite", "sqlalchemy.dialects.postgresql"}
    offenders = []
    for path in Path(tripl.worker.__path__[0]).rglob("*.py"):
        tree = ast.parse(path.read_text())
        inserts = {
            alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module in dialect_modules
            for alias in node.names
            if alias.name == "insert"
        }
        offenders += [
            f"{path.name}:{node.lineno}"
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in inserts
        ]
    assert offenders == []
