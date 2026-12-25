"""A shared fact scan that one metric's SQL breaks still collects the other metrics.

Every fact metric of a fact table is an aggregate column of one statement, so an
invalid filter on one of them fails the statement for all. The collector reruns
such a chunk per aggregate and blames only the aggregates that fail; a failure of
the warehouse itself is never multiplied into one failing scan per aggregate.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import psycopg.errors
import pytest
import requests
from _pytest.monkeypatch import MonkeyPatch
from clickhouse_connect.driver import exceptions as clickhouse
from databricks.sql import exc as databricks
from google.api_core import exceptions as google
from snowflake.connector import errors as snowflake
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from trino import exceptions as trino

from tripl.core.adapters.base import AggregateSpec, BaseAdapter
from tripl.core.adapters.synthetic import SyntheticCapabilityError
from tripl.models import Base
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricStatus,
    ScanInterval,
)
from tripl.models.fact_table import FactTable
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value_breakdown import MetricValueBreakdown
from tripl.models.project import Project
from tripl.tests.test_fact_metric_batched_collector import (
    B10,
    B10_UTC,
    B11,
    B11_UTC,
    _BatchAdapter,
    _make_single_metric,
    _patch,
    _seed_fact_table,
    _seed_project_and_ds,
    _values_for,
)
from tripl.worker.tasks._errors import ScanError
from tripl.worker.tasks.metrics import metric_collect

BAD_FILTER = "countyr = 'DE'"


def _unknown_column() -> Exception:
    return clickhouse.DatabaseError("Unknown expression identifier `countyr`", code=47)


@pytest.fixture
def session_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'isolation.db'}")
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


class _BrokenSpecAdapter(_BatchAdapter):
    """Fails any statement that contains a spec with the bad filter."""

    fail_main = True
    fail_breakdown = True
    error: Callable[[], Exception] = staticmethod(_unknown_column)

    def _check(self, specs: list[AggregateSpec]) -> None:
        if any("countyr" in (spec.filter_sql or "") for spec in specs):
            raise self.error()

    def get_time_bucketed_multi_aggregate(self, *args: Any, **kwargs: Any) -> Any:
        result = super().get_time_bucketed_multi_aggregate(*args, **kwargs)
        if self.fail_main:
            self._check(args[3])
        return result

    def get_time_bucketed_multi_aggregate_breakdown(self, *args: Any, **kwargs: Any) -> Any:
        result = super().get_time_bucketed_multi_aggregate_breakdown(*args, **kwargs)
        if self.fail_breakdown:
            self._check(args[4])
        return result


def _operand(fact_table: FactTable, filter_sql: str | None) -> dict[str, object]:
    operand: dict[str, object] = {"fact_table_id": str(fact_table.id), "aggregation": "count"}
    if filter_sql is not None:
        operand["filter_sql"] = filter_sql
    return operand


def _make_ratio(
    session: Session,
    project: Project,
    fact_table: FactTable,
    *,
    numerator_filter: str | None,
    denominator_filter: str | None,
) -> MetricDefinition:
    definition = MetricDefinition(
        id=uuid.uuid4(),
        project_id=project.id,
        name=f"ratio-{uuid.uuid4().hex[:6]}",
        display_name="Ratio",
        kind=MetricKind.fact,
        composition=MetricComposition.ratio,
        aggregation=MetricAggregation.count,
        fact_table_id=fact_table.id,
        config={
            "numerator": _operand(fact_table, numerator_filter),
            "denominator": _operand(fact_table, denominator_filter),
        },
        interval=ScanInterval.h1,
        status=MetricStatus.active,
        breakdown_columns=["country"],
    )
    session.add(definition)
    session.commit()
    return definition


def _make_broken(
    session: Session, project: Project, fact_table: FactTable, shape: str
) -> MetricDefinition:
    if shape == "single":
        return _make_single_metric(
            session,
            project,
            fact_table,
            aggregation=MetricAggregation.count,
            config={"filter_sql": BAD_FILTER},
            breakdown_columns=["country"],
        )
    return _make_ratio(
        session,
        project,
        fact_table,
        numerator_filter=BAD_FILTER if shape == "numerator" else None,
        denominator_filter=BAD_FILTER if shape == "denominator" else None,
    )


def _status(session: Session, metric_id: uuid.UUID) -> str | None:
    definition = session.get(MetricDefinition, metric_id)
    assert definition is not None
    return definition.last_collection_status


@pytest.mark.parametrize("failing_scan", ["main", "breakdown"])
@pytest.mark.parametrize("shape", ["single", "numerator", "denominator"])
def test_only_the_metric_with_the_invalid_filter_fails(
    session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
    shape: str,
    failing_scan: str,
) -> None:
    with session_factory() as session:
        project, data_source = _seed_project_and_ds(session)
        fact_table = _seed_fact_table(session, project, data_source)
        total = _make_single_metric(
            session,
            project,
            fact_table,
            aggregation=MetricAggregation.sum,
            config={"measure_column": "amount"},
            breakdown_columns=["country"],
        )
        rows = _make_single_metric(
            session, project, fact_table, aggregation=MetricAggregation.count, config={}
        )
        broken = _make_broken(session, project, fact_table, shape)
        sql, total_id, rows_id, broken_id = fact_table.sql, total.id, rows.id, broken.id

    sum_sig = (sql, MetricAggregation.sum, "amount", None)
    count_sig = (sql, MetricAggregation.count, None, None)
    adapter = _BrokenSpecAdapter(
        spec_values={sum_sig: {B10: 12.5, B11: 7.0}, count_sig: {B10: 3.0, B11: 4.0}},
        breakdown_rows={
            "country": [
                (B10, "US", False, {sum_sig: 8.0, count_sig: 2.0}),
                (B10, "FR", False, {sum_sig: 4.5, count_sig: 1.0}),
            ]
        },
    )
    adapter.fail_main = failing_scan == "main"
    _patch(monkeypatch, session_factory, adapter)

    result = metric_collect.collect_fact_metrics_batch.run(
        [str(total_id), str(rows_id), str(broken_id)]
    )

    assert (result["collected"], result["errors"]) == (2, 1)
    with session_factory() as session:
        assert _status(session, broken_id) == "error"
        assert _values_for(session, broken_id) == set()
        assert _status(session, total_id) == "success"
        assert _values_for(session, total_id) == {(B10_UTC, 12.5), (B11_UTC, 7.0)}
        assert _status(session, rows_id) == "success"
        assert _values_for(session, rows_id) == {(B10_UTC, 3.0), (B11_UTC, 4.0)}
        breakdowns = session.scalars(select(MetricValueBreakdown)).all()
        assert {
            (row.metric_definition_id, row.breakdown_value, row.value) for row in breakdowns
        } == {(total_id, "US", 8.0), (total_id, "FR", 4.5)}


def test_a_cell_that_is_not_a_number_fails_only_its_own_metric(
    session_factory: sessionmaker[Session], monkeypatch: MonkeyPatch
) -> None:
    with session_factory() as session:
        project, data_source = _seed_project_and_ds(session)
        fact_table = _seed_fact_table(session, project, data_source)
        good = _make_single_metric(
            session, project, fact_table, aggregation=MetricAggregation.count, config={}
        )
        text = _make_single_metric(
            session,
            project,
            fact_table,
            aggregation=MetricAggregation.max,
            config={"measure_column": "country"},
        )
        sql, good_id, text_id = fact_table.sql, good.id, text.id

    adapter = _BatchAdapter(
        spec_values={
            (sql, MetricAggregation.count, None, None): {B10: 3.0},
            (sql, MetricAggregation.max, "country", None): cast(
                "dict[datetime, float]", {B10: "US"}
            ),
        }
    )
    _patch(monkeypatch, session_factory, adapter)

    metric_collect.collect_fact_metrics_batch.run([str(good_id), str(text_id)])

    with session_factory() as session:
        assert _status(session, text_id) == "error"
        assert _status(session, good_id) == "success"
        assert _values_for(session, good_id) == {(B10_UTC, 3.0)}


QUERY_ERRORS: list[Exception] = [
    _unknown_column(),
    clickhouse.DatabaseError("Unknown identifier `timeout_ms`", code=47),
    psycopg.errors.UndefinedColumn("column countyr does not exist"),
    psycopg.errors.InvalidTextRepresentation("invalid input syntax"),
    psycopg.errors.DivisionByZero("division by zero"),
    google.BadRequest("Unrecognized name: countyr"),
    snowflake.ProgrammingError("invalid identifier 'COUNTYR'"),
    databricks.ServerOperationError("UNRESOLVED_COLUMN"),
    trino.TrinoUserError({"errorName": "COLUMN_NOT_FOUND"}),
    SyntheticCapabilityError("unsupported filter"),
    ValueError("could not convert string to float: 'US'"),
]

WAREHOUSE_FAILURES: list[Exception] = [
    clickhouse.OperationalError("Error executing HTTP request"),
    clickhouse.DatabaseError("Timeout exceeded", code=159),
    clickhouse.DatabaseError("Too many simultaneous queries", code=202),
    clickhouse.DatabaseError("Memory limit exceeded", code=241),
    psycopg.errors.QueryCanceled("canceling statement due to statement timeout"),
    psycopg.errors.AdminShutdown("terminating connection"),
    psycopg.OperationalError("server closed the connection unexpectedly"),
    psycopg.InterfaceError("connection already closed"),
    google.ServiceUnavailable("503"),
    google.TooManyRequests("429"),
    google.Forbidden("quota exceeded"),
    google.Unauthorized("401"),
    google.RetryError("Timeout of 600.0s exceeded", cause=TimeoutError()),
    snowflake.OperationalError("could not connect"),
    databricks.RequestError("request failed"),
    trino.TrinoConnectionError("failed to connect"),
    trino.Http503Error("503"),
    requests.ConnectionError("connection refused"),
    requests.Timeout("read timed out"),
    ConnectionResetError("reset"),
    TimeoutError("query exceeded the 30s timeout"),
    ScanError("reached the metric query row limit"),
]


def _ids(errors: list[Exception]) -> list[str]:
    return [f"{type(exc).__module__}.{type(exc).__name__}-{i}" for i, exc in enumerate(errors)]


SPECS = [
    AggregateSpec(key=f"k{i}", aggregation=MetricAggregation.count, filter_sql=f"f{i}")
    for i in range(3)
]


class _ScanProbe:
    """Records each statement's specs; fails a statement holding a key in ``failures``."""

    def __init__(self, failures: dict[str, Exception]) -> None:
        self.failures = failures
        self.calls: list[list[str]] = []
        self.errors: dict[str, Exception] = {}

    def _scan(self, specs: list[AggregateSpec]) -> tuple[list[str], list[tuple[object, ...]]]:
        keys = [spec.key for spec in specs]
        self.calls.append(keys)
        for key in keys:
            if key in self.failures:
                raise self.failures[key]
        return ["bucket", *keys], [(bucket, *(f"{bucket}{key}" for key in keys)) for bucket in "ab"]

    def run(self) -> list[tuple[object, ...]]:
        return metric_collect._scan_isolating_bad_specs(
            cast(BaseAdapter, SimpleNamespace(get_columns=lambda sql: [])),
            fact_table=cast(FactTable, SimpleNamespace(id="ft", sql="SELECT 1")),
            specs=SPECS,
            errors=self.errors,
            group_columns=1,
            scan=self._scan,
        )


@pytest.mark.parametrize("error", QUERY_ERRORS, ids=_ids(QUERY_ERRORS))
def test_a_query_error_is_blamed_on_its_spec_and_later_chunks_stay_shared(
    error: Exception,
) -> None:
    probe = _ScanProbe({"k1": error})
    expected = [("a", "ak0", None, "ak2"), ("b", "bk0", None, "bk2")]

    assert probe.run() == expected
    assert probe.errors == {"k1": error}
    assert probe.calls == [["k0", "k1", "k2"], ["k0"], ["k1"], ["k2"]]

    probe.calls.clear()
    assert probe.run() == expected
    assert probe.calls == [["k0", "k2"]]


@pytest.mark.parametrize("error", WAREHOUSE_FAILURES, ids=_ids(WAREHOUSE_FAILURES))
def test_a_warehouse_failure_is_not_rescanned_per_spec(error: Exception) -> None:
    probe = _ScanProbe({"k0": error})

    assert probe.run() == []
    assert probe.calls == [["k0", "k1", "k2"]]
    assert probe.errors == dict.fromkeys(["k0", "k1", "k2"], error)


def test_an_outage_during_the_rescan_stops_it() -> None:
    bad_filter, outage = _unknown_column(), ConnectionResetError("reset")
    probe = _ScanProbe({"k0": bad_filter, "k1": outage})

    probe.run()

    assert probe.calls == [["k0", "k1", "k2"], ["k0"], ["k1"]]
    assert probe.errors == {"k0": bad_filter, "k1": outage, "k2": outage}
