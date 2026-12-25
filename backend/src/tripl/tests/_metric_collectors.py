"""Metrics of each collector kind and the adapters they read."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.base import ColumnInfo
from tripl.core.adapters.registry import set_adapter_factory
from tripl.core.bucketing import to_utc
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricStatus,
    ScanInterval,
)
from tripl.models.event_metric import EventMetric
from tripl.models.fact_table import FactTable
from tripl.models.metric_definition import MetricDefinition
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.worker.db import set_worker_session_factory
from tripl.worker.tasks.metrics import metric_collect

BASE = datetime(2026, 1, 1, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)


def _b(hour: int) -> datetime:
    """The bucket ``hour`` hours after the fixture's base instant."""
    return BASE + HOUR * hour


def _seed_project_and_ds(session: Session) -> tuple[Project, DataSource]:
    project = Project(
        id=uuid.uuid4(),
        name="Metrics Project",
        slug=f"metrics-{uuid.uuid4().hex[:8]}",
        description="",
    )
    data_source = DataSource(
        id=uuid.uuid4(),
        name=f"Metrics DS {uuid.uuid4().hex[:8]}",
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


def _seed_fact_table(session: Session, project: Project, data_source: DataSource) -> FactTable:
    fact_table = FactTable(
        id=uuid.uuid4(),
        project_id=project.id,
        name=f"ft-{uuid.uuid4().hex[:6]}",
        display_name="Revenue Facts",
        data_source_id=data_source.id,
        sql="SELECT ts, amount, user_id FROM revenue",
        timestamp_column="ts",
        columns=[
            {"name": "ts", "type": "timestamp"},
            {"name": "amount", "type": "number"},
            {"name": "user_id", "type": "string"},
        ],
        identifier_columns=["user_id"],
        row_filters=[],
    )
    session.add(fact_table)
    session.commit()
    return fact_table


def _make_fact_metric(
    session: Session, project: Project, fact_table: FactTable, **overrides: object
) -> MetricDefinition:
    values: dict[str, object] = {
        "composition": MetricComposition.single,
        "aggregation": MetricAggregation.sum,
        "config": {"measure_column": "amount"},
    }
    values.update(overrides)
    definition = MetricDefinition(
        id=uuid.uuid4(),
        project_id=project.id,
        name=f"fact-{uuid.uuid4().hex[:6]}",
        display_name="Revenue",
        kind=MetricKind.fact,
        fact_table_id=fact_table.id,
        interval=ScanInterval.h1,
        status=MetricStatus.active,
        **values,
    )
    session.add(definition)
    session.commit()
    return definition


class _FactAdapter:
    """Fake warehouse adapter recording what the collector introspects.

    ``columns`` is what ``get_columns`` reports for ANY query, so a test can
    withhold a column the metric references and watch the collector notice.
    """

    def __init__(
        self,
        rows: list[tuple[object, ...]],
        *,
        columns: list[str] | None = None,
        breakdown_rows: list[tuple[object, ...]] | None = None,
    ) -> None:
        self._rows = rows
        self._columns = ["ts", "amount", "user_id"] if columns is None else columns
        self._breakdown_rows = breakdown_rows or []
        self.column_queries: list[str] = []
        self.aggregate_calls = 0
        self.breakdown_calls: list[str] = []

    def test_connection(self) -> bool:
        return True

    def get_columns(self, base_query: str) -> list[ColumnInfo]:
        self.column_queries.append(base_query)
        return [ColumnInfo(name=name, type_name="String") for name in self._columns]

    def get_time_bucketed_aggregate(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        agg_fn: MetricAggregation,
        measure_column: str | None,
        regular_columns: list[str],
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None,
        time_from: datetime,
        time_to: datetime,
        limit: int = 100000,
    ) -> tuple[list[str], list[str], list[tuple[object, ...]]]:
        self.aggregate_calls += 1
        return ([], [], self._rows)

    def get_time_bucketed_aggregate_breakdown(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        agg_fn: MetricAggregation,
        measure_column: str | None,
        breakdown_column: str,
        regular_columns: list[str],
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None,
        time_from: datetime,
        time_to: datetime,
        values_limit: int | None = None,
        limit: int = 100000,
    ) -> tuple[list[str], list[str], list[tuple[object, ...]]]:
        self.breakdown_calls.append(breakdown_column)
        return ([breakdown_column], [], self._breakdown_rows)

    def close(self) -> None:
        return None


def _patch_fact_collector(
    monkeypatch: MonkeyPatch,
    *,
    session_factory: sessionmaker[Session],
    adapter: object,
    window: tuple[datetime, datetime] = (_b(10), _b(12)),
) -> None:
    set_worker_session_factory(session_factory)
    set_adapter_factory(lambda ds: adapter)
    monkeypatch.setattr(metric_collect, "_resolve_value_window", lambda *a, **k: window)


def _seed_scan_config(session: Session, project: Project, data_source: DataSource) -> ScanConfig:
    config = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=data_source.id,
        project_id=project.id,
        name="Source Scan",
        base_query="SELECT ts, user_id FROM events",
        time_column="ts",
        cardinality_threshold=100,
        interval="1h",
    )
    session.add(config)
    session.commit()
    return config


def _seed_numerator_metrics(
    session: Session, scan_config: ScanConfig, event_id: uuid.UUID, counts: dict[datetime, int]
) -> None:
    for bucket, count in counts.items():
        session.add(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=scan_config.id,
                event_id=event_id,
                event_type_id=None,
                bucket=bucket,
                count=count,
            )
        )
    session.commit()


def _make_per_user_metric(
    session: Session, project: Project, numerator_event_id: uuid.UUID, **overrides: object
) -> MetricDefinition:
    definition = MetricDefinition(
        id=uuid.uuid4(),
        project_id=project.id,
        name=f"per-user-{uuid.uuid4().hex[:6]}",
        display_name="Events per user",
        kind=MetricKind.event_composition,
        composition=MetricComposition.per_distinct_user,
        numerator_event_id=numerator_event_id,
        status=MetricStatus.active,
        **overrides,
    )
    session.add(definition)
    session.commit()
    return definition


class _DistinctUserAdapter:
    """Denominator adapter that records its window and answers over it.

    Returning one row per bucket of the REQUESTED window (rather than a canned
    list) is what lets a test see how far back the collector reached.
    """

    def __init__(self, *, columns: list[str] | None = None, users_per_bucket: float = 10.0) -> None:
        self._columns = ["ts", "user_id"] if columns is None else columns
        self._users_per_bucket = users_per_bucket
        self.column_queries: list[str] = []
        self.windows: list[tuple[datetime, datetime]] = []
        self.measure_columns: list[str | None] = []

    def test_connection(self) -> bool:
        return True

    def get_columns(self, base_query: str) -> list[ColumnInfo]:
        self.column_queries.append(base_query)
        return [ColumnInfo(name=name, type_name="String") for name in self._columns]

    def get_time_bucketed_aggregate(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        agg_fn: MetricAggregation,
        measure_column: str | None,
        regular_columns: list[str],
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None,
        time_from: datetime,
        time_to: datetime,
        limit: int = 100000,
    ) -> tuple[list[str], list[str], list[tuple[object, ...]]]:
        assert agg_fn is MetricAggregation.count_distinct
        self.windows.append((to_utc(time_from), to_utc(time_to)))
        self.measure_columns.append(measure_column)
        rows: list[tuple[object, ...]] = []
        bucket = to_utc(time_from)
        while bucket < to_utc(time_to):
            rows.append((bucket, self._users_per_bucket))
            bucket += HOUR
        return ([], [], rows)

    def close(self) -> None:
        return None
