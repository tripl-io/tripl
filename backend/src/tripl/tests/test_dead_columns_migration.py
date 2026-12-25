"""The migration that drops unread columns and folds a fact metric's ``row_filter``."""

from __future__ import annotations

import importlib.util
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

_MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "alembic"
    / "versions"
    / "c4e8a2f6d1b9_drop_dead_columns_fold_row_filter.py"
)

_metadata = sa.MetaData()
_metrics = sa.Table(
    "metric_definitions",
    _metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("kind", sa.String(32)),
    sa.Column("config", sa.JSON()),
)
_states = sa.Table(
    "alert_rule_states",
    _metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("scope_type", sa.String(32)),
    sa.Column("scan_config_id", sa.Uuid(), nullable=True),
)
sa.Table(
    "worker_jobs",
    _metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("max_retries", sa.Integer(), nullable=False),
)
sa.Table(
    "scan_configs",
    _metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("app_version_keep_releases", sa.Integer()),
)


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("_dead_columns", _MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def conn() -> Iterator[sa.Connection]:
    engine = sa.create_engine("sqlite://")
    _metadata.create_all(engine)
    with engine.begin() as connection:
        yield connection
    engine.dispose()


def _upgrade(conn: sa.Connection) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        _migration().upgrade()


_OPERANDS: list[tuple[dict[str, object], dict[str, object]]] = [
    ({"row_filter": "a"}, {"row_filters": ["a"]}),
    ({"row_filter": "b", "row_filters": ["a"]}, {"row_filters": ["a", "b"]}),
    ({"row_filter": "a", "row_filters": ["a"]}, {"row_filters": ["a"]}),
    ({"row_filter": "a", "row_filters": None}, {"row_filters": ["a"]}),
    ({"row_filter": None}, {}),
    ({"row_filter": "", "row_filters": ["a"]}, {"row_filters": ["a"]}),
    ({"filter_sql": "x > 0"}, {"filter_sql": "x > 0"}),
]


@pytest.mark.parametrize(("stored", "folded"), _OPERANDS)
@pytest.mark.parametrize("place", ["top", "numerator", "denominator"])
def test_the_filter_name_joins_the_list_wherever_it_is_stored(
    conn: sa.Connection, place: str, stored: dict[str, object], folded: dict[str, object]
) -> None:
    before = stored if place == "top" else {place: stored}
    after = folded if place == "top" else {place: folded}
    conn.execute(_metrics.insert(), {"id": uuid.uuid4(), "kind": "fact", "config": before})

    _upgrade(conn)

    assert conn.scalar(sa.select(_metrics.c.config)) == after


def test_a_metric_of_another_kind_keeps_its_config(conn: sa.Connection) -> None:
    config = {"row_filter": "a"}
    conn.execute(_metrics.insert(), {"id": uuid.uuid4(), "kind": "sql", "config": config})

    _upgrade(conn)

    assert conn.scalar(sa.select(_metrics.c.config)) == config


def test_only_metric_states_with_a_scan_are_deleted(conn: sa.Connection) -> None:
    scan = uuid.uuid4()
    conn.execute(
        _states.insert(),
        [
            {"id": uuid.uuid4(), "scope_type": scope, "scan_config_id": scan_id}
            for scope in ("metric", "event")
            for scan_id in (scan, None)
        ],
    )

    _upgrade(conn)

    left = {
        tuple(row)
        for row in conn.execute(sa.select(_states.c.scope_type, _states.c.scan_config_id))
    }
    assert left == {("metric", None), ("event", scan), ("event", None)}


def test_the_unread_columns_are_gone(conn: sa.Connection) -> None:
    _upgrade(conn)

    inspector = sa.inspect(conn)
    for table in ("worker_jobs", "scan_configs"):
        assert [column["name"] for column in inspector.get_columns(table)] == ["id"]
