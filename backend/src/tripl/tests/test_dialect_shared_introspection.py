"""What the SQL adapters share beside statements: the schema browse, time types, buckets, builds."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from tripl.core.adapters import postgres
from tripl.core.adapters.athena import AthenaAdapter
from tripl.core.adapters.base import BaseAdapter
from tripl.core.adapters.bigquery import BigQueryAdapter
from tripl.core.adapters.databricks import DatabricksAdapter
from tripl.core.adapters.dialect_sql_adapter import DialectSqlAdapter
from tripl.core.adapters.errors import WarehouseCapabilityError
from tripl.core.adapters.registry import adapter_class, build_adapter
from tripl.core.adapters.snowflake import SnowflakeAdapter
from tripl.core.adapters.sql_common import epoch_grid
from tripl.core.adapters.trino import TrinoAdapter
from tripl.core.bucketing import floor_to_bucket
from tripl.core.intervals import INTERVALS
from tripl.models.data_source import DataSource

_REFUSING = [
    (BigQueryAdapter, "TIMESTAMP, DATETIME or DATE", "TIMESTAMP/DATETIME"),
    (DatabricksAdapter, "TIMESTAMP, TIMESTAMP_NTZ or DATE", "TIMESTAMP"),
    (SnowflakeAdapter, "TIMESTAMP_NTZ, TIMESTAMP_LTZ, TIMESTAMP_TZ or DATE", "TIMESTAMP"),
    (TrinoAdapter, "timestamp, timestamp with time zone or date", "timestamp"),
    (AthenaAdapter, "timestamp, timestamp with time zone or date", "timestamp"),
]


@pytest.mark.parametrize(("cls", "types", "sub_day_types"), _REFUSING)
def test_a_column_without_the_needed_time_is_refused_by_name(
    cls: type[DialectSqlAdapter], types: str, sub_day_types: str
) -> None:
    adapter = cls.primed({"t": "TIME", "d": "DATE"})
    label = cls.engine_label
    with pytest.raises(WarehouseCapabilityError) as no_date:
        adapter._bucket_expression("t", "1d")
    assert str(no_date.value) == (
        f"{label}: time column 't' has type TIME, which carries no date and cannot be used "
        f"as a time column. Use a {types} column."
    )
    for interval in ("15m", "1h", "6h"):
        with pytest.raises(WarehouseCapabilityError) as no_time:
            adapter._bucket_expression("d", interval)
        assert str(no_time.value) == (
            f"{label}: time column 'd' is a DATE, which has no time-of-day, so it cannot be "
            f"bucketed at '{interval}'. Use the 1d or 1w interval, or a {sub_day_types} column."
        )
    for interval in ("1d", "1w"):
        assert adapter._bucket_expression("d", interval)


@pytest.mark.parametrize("interval", sorted(INTERVALS))
def test_the_epoch_grid_is_the_bucket_contract(interval: str) -> None:
    width, offset, restore = epoch_grid(interval)
    origin = int(restore.removeprefix(" + ") or 0)
    assert offset == (f" - {origin}" if origin else "")
    start = datetime(1969, 12, 20, 23, 59, 59, tzinfo=UTC)
    for step in range(60):
        moment = start + timedelta(hours=11 * step, seconds=step)
        seconds = int(moment.timestamp())
        bucket = (seconds - origin) // width * width + origin
        assert datetime.fromtimestamp(bucket, UTC) == floor_to_bucket(moment, interval)


@pytest.mark.parametrize("cls", [DatabricksAdapter, SnowflakeAdapter, TrinoAdapter, AthenaAdapter])
def test_only_the_default_schema_keeps_bare_table_names(
    cls: type[DialectSqlAdapter], monkeypatch: pytest.MonkeyPatch
) -> None:
    default, other = ("WEB", "MARTS") if cls is SnowflakeAdapter else ("web", "marts")
    rows = [
        (default, "events", "id", "int"),
        (other, "events", "id", "int"),
        (default, "events", "name", "text"),
    ]
    sent: list[tuple[str, object]] = []

    def run(
        self: object, sql: str, params: object = None, *, timeout_cap: float | None = None
    ) -> tuple[list[str], list[tuple[object, ...]]]:
        sent.append((sql, timeout_cap))
        return [], list(rows)

    monkeypatch.setattr(cls, "_run", run)
    adapter = cls.primed({})
    for name, value in {"_catalog": "c", "_database": "c", "_schema": "web"}.items():
        monkeypatch.setattr(adapter, name, value, raising=False)
    monkeypatch.setattr(adapter, "_schema_allowlist", ("marts",))
    tables = {
        table.name: [column.name for column in table.columns]
        for table in adapter.get_schema_tables()
    }
    assert tables == {"events": ["id", "name"], f"{other}.events": ["id"]}
    [(sql, cap)] = sent
    assert "WHERE table_schema IN (" in sql
    assert cap == 30


@pytest.mark.parametrize(
    ("cls", "settings"),
    [
        (BigQueryAdapter, {"host": "proj"}),
        (DatabricksAdapter, {"host": "h", "http_path": "/sql"}),
        (SnowflakeAdapter, {"host": "h", "account": "a", "warehouse": "w"}),
        (TrinoAdapter, {"host": "h", "port": 443}),
        (AthenaAdapter, {"region": "eu-west-1"}),
    ],
)
def test_a_constructor_refuses_a_setting_it_does_not_know(
    cls: type[BaseAdapter], settings: dict[str, object]
) -> None:
    arguments = {"database": "d", "password": "p", **settings}
    with pytest.raises(TypeError, match="unexpected keyword argument 'timeout_second'"):
        cls(**arguments, timeout_second=5)  # type: ignore[call-arg]


@pytest.mark.parametrize("db_type", ["postgres", "greenplum", "redshift"])
def test_each_libpq_type_builds_its_own_class(
    db_type: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    connected: list[dict[str, object]] = []

    def connect(**kwargs: object) -> MagicMock:
        connected.append(kwargs)
        return MagicMock()

    monkeypatch.setattr(postgres.psycopg, "connect", connect)
    adapter = build_adapter(
        DataSource(
            name="w",
            db_type=db_type,
            host="localhost",
            port=5439,
            database_name="d",
            username="u",
            password_encrypted="",
        )
    )
    assert type(adapter) is adapter_class(db_type)
    assert [kwargs["port"] for kwargs in connected] == [5439]
