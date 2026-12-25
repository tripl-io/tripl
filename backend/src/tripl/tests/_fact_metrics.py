"""A fact table, its metrics and a batching adapter."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.base import AggregateSpec, ColumnInfo
from tripl.core.adapters.registry import set_adapter_factory
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricStatus,
    ScanInterval,
)
from tripl.models.fact_table import FactTable
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.project import Project
from tripl.worker.db import set_worker_session_factory
from tripl.worker.tasks.metrics import metric_collect

# Naive bucket constants match what the fake adapter "returns" from the warehouse.
# The collection window and buckets read back from the ORM are UTC-aware.
B10 = datetime(2026, 1, 1, 10)
B11 = datetime(2026, 1, 1, 11)
B10_UTC = B10.replace(tzinfo=UTC)
B11_UTC = B11.replace(tzinfo=UTC)
WINDOW_FROM = datetime(2026, 1, 1, 10, tzinfo=UTC)
WINDOW_TO = datetime(2026, 1, 1, 12, tzinfo=UTC)

# Spec signature the fake adapter resolves canned values by.
_SpecSig = tuple[str, MetricAggregation, str | None, str | None]


class _BatchAdapter:
    """Fake adapter returning canned multi-aggregate rows; counts its calls.

    ``spec_values`` maps a ``(base_query, aggregation, column, filter_sql)``
    signature to a per-bucket value dict. ``breakdown_rows`` maps a breakdown
    column to a list of ``(bucket, breakdown_value, is_other, {sig: value})``
    tuples. A single shared instance is returned for every source, so
    call counts accumulate across fact tables that share a data source.
    """

    def __init__(
        self,
        *,
        spec_values: dict[_SpecSig, dict[datetime, float]],
        breakdown_rows: dict[str, list[tuple[datetime, str, bool, dict[_SpecSig, float]]]]
        | None = None,
        columns: tuple[str, ...] = ("ts", "amount", "user_id", "country"),
    ) -> None:
        self._spec_values = spec_values
        self._breakdown_rows = breakdown_rows or {}
        self._columns = columns
        self.multi_calls = 0
        self.breakdown_calls = 0
        self.seen_multi_intervals: list[str] = []
        self.seen_specs: list[list[AggregateSpec]] = []
        self.seen_breakdown_specs: list[list[AggregateSpec]] = []
        self.seen_multi_windows: list[tuple[datetime, datetime]] = []

    def test_connection(self) -> bool:
        return True

    def get_columns(self, base_query: str) -> list[ColumnInfo]:
        return [ColumnInfo(name=name, type_name="String") for name in self._columns]

    def _values(self, base_query: str, spec: AggregateSpec) -> dict[datetime, float]:
        return self._spec_values.get(
            (base_query, spec.aggregation, spec.column, spec.filter_sql), {}
        )

    def get_time_bucketed_multi_aggregate(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        specs: list[AggregateSpec],
        time_from: datetime,
        time_to: datetime,
        *,
        limit: int = 100000,
    ) -> tuple[list[str], list[tuple[object, ...]]]:
        self.multi_calls += 1
        self.seen_multi_intervals.append(interval)
        self.seen_specs.append(list(specs))
        self.seen_multi_windows.append((time_from, time_to))
        col_names = ["bucket", *[spec.key for spec in specs]]
        buckets = sorted({bucket for spec in specs for bucket in self._values(base_query, spec)})
        rows: list[tuple[object, ...]] = []
        for bucket in buckets:
            row: list[object] = [bucket]
            for spec in specs:
                row.append(self._values(base_query, spec).get(bucket))
            rows.append(tuple(row))
        return col_names, rows

    def get_time_bucketed_multi_aggregate_breakdown(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        breakdown_column: str,
        specs: list[AggregateSpec],
        time_from: datetime,
        time_to: datetime,
        *,
        values_limit: int | None = None,
        limit: int = 100000,
    ) -> tuple[list[str], list[tuple[object, ...]]]:
        self.breakdown_calls += 1
        self.seen_breakdown_specs.append(list(specs))
        col_names = ["bucket", "breakdown_value", "is_other", *[spec.key for spec in specs]]
        rows: list[tuple[object, ...]] = []
        for bucket, value, is_other, sig_values in self._breakdown_rows.get(breakdown_column, []):
            row: list[object] = [bucket, value, is_other]
            for spec in specs:
                row.append(
                    sig_values.get((base_query, spec.aggregation, spec.column, spec.filter_sql))
                )
            rows.append(tuple(row))
        return col_names, rows

    def close(self) -> None:
        return None


def _seed_project_and_ds(session: Session) -> tuple[Project, DataSource]:
    project = Project(
        id=uuid.uuid4(),
        name="Batch Project",
        slug=f"batch-{uuid.uuid4().hex[:8]}",
        description="",
    )
    data_source = DataSource(
        id=uuid.uuid4(),
        name=f"Batch DS {uuid.uuid4().hex[:8]}",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    session.add_all([project, data_source])
    session.commit()
    return project, data_source


def _seed_fact_table(
    session: Session,
    project: Project,
    data_source: DataSource,
    *,
    sql: str = "SELECT ts, amount, user_id, country FROM revenue",
    row_filters: list[dict[str, str]] | None = None,
) -> FactTable:
    fact_table = FactTable(
        id=uuid.uuid4(),
        project_id=project.id,
        name=f"ft-{uuid.uuid4().hex[:6]}",
        display_name="Revenue Facts",
        data_source_id=data_source.id,
        sql=sql,
        timestamp_column="ts",
        columns=[
            {"name": "ts", "type": "timestamp"},
            {"name": "amount", "type": "number"},
            {"name": "user_id", "type": "string"},
            {"name": "country", "type": "string"},
        ],
        identifier_columns=["user_id"],
        row_filters=row_filters or [],
    )
    session.add(fact_table)
    session.commit()
    return fact_table


def _make_single_metric(
    session: Session,
    project: Project,
    fact_table: FactTable,
    *,
    aggregation: MetricAggregation,
    config: dict[str, object],
    **overrides: object,
) -> MetricDefinition:
    definition = MetricDefinition(
        id=uuid.uuid4(),
        project_id=project.id,
        name=f"fact-{uuid.uuid4().hex[:6]}",
        display_name="Revenue",
        kind=MetricKind.fact,
        composition=MetricComposition.single,
        aggregation=aggregation,
        fact_table_id=fact_table.id,
        config=config,
        interval=ScanInterval.h1,
        status=MetricStatus.active,
        **overrides,
    )
    session.add(definition)
    session.commit()
    return definition


def _patch(
    monkeypatch: MonkeyPatch,
    factory: sessionmaker[Session],
    adapter: _BatchAdapter,
    *,
    window: tuple[datetime, datetime] = (WINDOW_FROM, WINDOW_TO),
) -> None:
    set_worker_session_factory(factory)
    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(metric_collect, "_resolve_value_window", lambda *a, **k: window)


def _values_for(session: Session, definition_id: uuid.UUID) -> set[tuple[datetime, float]]:
    rows = (
        session.execute(
            select(MetricValue).where(MetricValue.metric_definition_id == definition_id)
        )
        .scalars()
        .all()
    )
    return {(row.bucket, row.value) for row in rows}
