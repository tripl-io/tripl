"""One bucketed-aggregate read per shape, and a value alias no measure can carry."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy.orm import Session

from tripl.core.adapters.base import AggregateSpec, BaseAdapter
from tripl.core.adapters.demo_memory import DemoMemoryAdapter
from tripl.core.adapters.measure_validator import dialect_for_db_type
from tripl.core.adapters.multi_aggregate_sql import compile_time_bucketed_multi_aggregate_sql
from tripl.core.adapters.registry import adapter_class, supported_db_types
from tripl.models.domain_enums import MetricAggregation, ScanInterval
from tripl.models.fact_table import FactTable
from tripl.models.scan_config import ScanConfig
from tripl.tests._fake_warehouse import FakeWarehouse
from tripl.worker.tasks.metrics._fact_conditions import _operand_from_config
from tripl.worker.tasks.metrics.metric_collect import (
    _aggregate_fact_window,
    _collect_distinct_user_series,
)

_BUCKET = datetime(2026, 4, 1, 10, tzinfo=UTC)
_FROM = datetime(2026, 4, 1, tzinfo=UTC)
_TO = datetime(2026, 4, 2, tzinfo=UTC)
_SQL_TYPES = [db_type for db_type in supported_db_types() if db_type != "synthetic"]
_FACT_TABLE_ID = "00000000-0000-0000-0000-000000000001"


@pytest.mark.parametrize(
    "cls",
    [BaseAdapter, DemoMemoryAdapter, *(adapter_class(db_type) for db_type in _SQL_TYPES)],
    ids=lambda cls: cls.__name__,
)
def test_every_adapter_offers_one_aggregate_read_per_shape(cls: type[BaseAdapter]) -> None:
    reads = {name for name in dir(cls) if name.startswith("get_time_bucketed")}
    assert reads == {
        "get_time_bucketed_counts",
        "get_time_bucketed_breakdown_counts_multi",
        "get_time_bucketed_multi_aggregate",
        "get_time_bucketed_multi_aggregate_breakdown",
    }


@pytest.mark.parametrize("aggregation", list(MetricAggregation))
def test_the_series_preview_never_aliases_its_value_to_a_source_column(
    aggregation: MetricAggregation,
) -> None:
    columns = ("ts", "value", "bucket", "count")
    for measure in columns:
        warehouse = FakeWarehouse(multi_aggregate_rows=[(_BUCKET, 3)])
        values = _aggregate_fact_window(
            warehouse,
            fact_table=FactTable(name="f", sql="SELECT * FROM f", timestamp_column="ts"),
            operand=_operand_from_config(
                {
                    "fact_table_id": _FACT_TABLE_ID,
                    "aggregation": aggregation.value,
                    "measure_column": measure,
                    "distinct_column": measure,
                }
            ),
            allowed_columns=set(columns),
            dialect=dialect_for_db_type("clickhouse"),
            interval_code="1h",
            chunk_from=_FROM,
            chunk_to=_TO,
        )

        [call] = warehouse.calls_to("get_time_bucketed_multi_aggregate")
        [spec] = call["specs"]
        assert values == {_BUCKET: 3.0}
        assert spec.aggregation is aggregation
        assert spec.column == (None if aggregation is MetricAggregation.count else measure)
        assert spec.key not in columns


@pytest.mark.parametrize("user_column", ["user_id", "value", "bucket"])
def test_the_distinct_user_series_never_aliases_its_value_to_a_source_column(
    user_column: str,
) -> None:
    warehouse = FakeWarehouse(
        columns={"ts": "DateTime", user_column: "String"}, multi_aggregate_rows=[(_BUCKET, 4)]
    )
    config = ScanConfig(
        data_source_id=_FACT_TABLE_ID,
        base_query="SELECT * FROM e",
        time_column="ts",
        interval=ScanInterval.h1,
    )
    values = _collect_distinct_user_series(
        cast(Session, SimpleNamespace(get=lambda *_: object())),
        scan_config=config,
        user_id_column=user_column,
        time_from=_FROM,
        time_to=_TO,
        connect=lambda _ds: warehouse,
    )

    [call] = warehouse.calls_to("get_time_bucketed_multi_aggregate")
    [spec] = call["specs"]
    assert values == {_BUCKET: 4.0}
    assert (spec.aggregation, spec.column) == (MetricAggregation.count_distinct, user_column)
    assert spec.key not in ("ts", user_column)


@pytest.mark.parametrize("db_type", _SQL_TYPES)
@pytest.mark.parametrize("aggregation", list(MetricAggregation))
def test_every_dialect_holds_the_measure_to_the_introspected_columns(
    db_type: str, aggregation: MetricAggregation
) -> None:
    arguments: dict[str, Any] = {
        "db_type": db_type,
        "base_query": "SELECT * FROM f",
        "time_column": "ts",
        "interval": "1h",
        "time_from": _FROM,
        "time_to": _TO,
        "column_types": {"ts": "timestamp", "amount": "double"},
    }
    names, sql = compile_time_bucketed_multi_aggregate_sql(
        **arguments, specs=[AggregateSpec("_value", aggregation, "amount")]
    )
    quote = "`" if db_type in ("bigquery", "clickhouse", "databricks") else '"'
    call = {
        MetricAggregation.count: "count(*)",
        MetricAggregation.count_distinct: f"count(DISTINCT {quote}amount{quote})",
    }.get(aggregation, f"{aggregation.value}({quote}amount{quote})")
    assert names == ["bucket", "_value"]
    assert f"{call} AS {quote}_value{quote}" in sql

    with pytest.raises(ValueError, match="not found in query result"):
        compile_time_bucketed_multi_aggregate_sql(
            **arguments, specs=[AggregateSpec("_value", aggregation, "price")]
        )
