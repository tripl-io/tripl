"""The in-memory SQL engine evaluates a row filter, or refuses it.

A filter it misreads produces a WRONG NUMBER rather than an error, so every test
asserts a value relationship rather than "something came back".
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

# ``tripl.worker.tasks`` participates in an import cycle that only resolves when
# ``celery_app`` starts the load; entering any other way raises ImportError on a
# partially initialised module.
import tripl.worker.app  # noqa: F401
from tripl.core.adapters import memory_sql
from tripl.core.adapters.base import AggregateSpec
from tripl.core.adapters.errors import WarehouseCapabilityError
from tripl.core.adapters.measure_validator import (
    SqlDialect,
    quote_sql_string_literal,
)
from tripl.models.domain_enums import MetricAggregation as MA
from tripl.models.fact_table import FactTable
from tripl.tests._memory_rows import RowsAdapter
from tripl.worker.tasks.metrics._fact_conditions import (
    _FactCondition,
    _FactOperand,
    _resolve_batch_operand,
    _resolve_condition_fragment,
    _resolve_fact_operand_query,
)

ANCHOR = datetime(2026, 6, 1, tzinfo=UTC)


_ORDERS_SQL = "SELECT created_at, amount, currency, user_id, country, status FROM orders"
_COMPLETED_FILTER = "status = 'completed'"
#: The spellings a filter reaches the engine in: PostgreSQL's is what the collector
#: compiles for a demo source, the back-tick one is what users also write.
_DIALECTS = (SqlDialect.postgres, SqlDialect.clickhouse)


def _adapter() -> RowsAdapter:
    return RowsAdapter.month_before(ANCHOR)


def _orders_fact_table() -> FactTable:
    """A transient copy of the demo's orders fact table (no session needed)."""
    return FactTable(
        id=uuid.uuid4(),
        name="orders",
        sql=_ORDERS_SQL,
        timestamp_column="created_at",
        columns=[
            {"name": "created_at", "type": "timestamp"},
            {"name": "amount", "type": "number"},
            {"name": "currency", "type": "string"},
            {"name": "user_id", "type": "string"},
            {"name": "country", "type": "string"},
            {"name": "status", "type": "string"},
        ],
        row_filters=[{"name": "completed", "sql": _COMPLETED_FILTER}],
    )


def _counts(adapter: RowsAdapter, filter_sql: str | None) -> dict[datetime, object]:
    """Daily counts over the orders table, optionally through ``filter_sql``."""
    time_from, time_to = ANCHOR - timedelta(days=6), ANCHOR
    spec = AggregateSpec(key="cnt", aggregation=MA.count, filter_sql=filter_sql)
    _columns, rows = adapter.get_time_bucketed_multi_aggregate(
        _ORDERS_SQL, "created_at", "1d", [spec], time_from, time_to
    )
    return {bucket: value for bucket, value in rows}


def _condition_fragment(operator: str, value: object, dialect: SqlDialect) -> str:
    """Compile one visual condition the way the collector compiles it."""
    return _resolve_condition_fragment(
        _FactCondition(column="status", operator=operator, value=value),
        dialect=dialect,
        column_types={"status": "string"},
    )


# --------------------------------------------------------------------------- #
# both identifier and literal spellings
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("dialect", _DIALECTS)
def test_compiled_structured_condition_filters_like_the_free_text_form(dialect: SqlDialect) -> None:
    """A compiled ``eq`` condition selects exactly the rows the bare form does."""
    fragment = _condition_fragment("eq", "completed", dialect)
    assert not fragment.startswith("status"), fragment

    adapter = _adapter()
    compiled = _counts(adapter, fragment)
    free_text = _counts(adapter, _COMPLETED_FILTER)
    unfiltered = _counts(adapter, None)

    assert compiled == free_text
    assert set(compiled) == set(unfiltered)
    assert all(compiled[bucket] is not None for bucket in compiled)
    # A real subset: the demo's statuses are weighted, never all 'completed'.
    assert all(compiled[bucket] < unfiltered[bucket] for bucket in compiled)


@pytest.mark.parametrize("dialect", _DIALECTS)
def test_compiled_ne_condition_does_not_match_every_row(dialect: SqlDialect) -> None:
    """``!=`` partitions the bucket instead of returning the unfiltered total."""
    adapter = _adapter()
    matching = _counts(adapter, _condition_fragment("ne", "completed", dialect))
    complement = _counts(adapter, _condition_fragment("eq", "completed", dialect))
    unfiltered = _counts(adapter, None)

    for bucket, total in unfiltered.items():
        assert matching[bucket] + complement[bucket] == total, bucket
        assert matching[bucket] != total, bucket


def test_unknown_filter_column_is_refused_rather_than_read_as_null() -> None:
    """A column the table does not have raises instead of silently matching none."""
    adapter = _adapter()
    with pytest.raises(WarehouseCapabilityError, match="Unsupported filter column"):
        _counts(adapter, "`nope` = 'x'")


def test_dot_qualified_filter_column_is_refused() -> None:
    """``\\`t\\`.\\`col\\``` names an alias the tables do not have."""
    adapter = _adapter()
    with pytest.raises(WarehouseCapabilityError, match="Unsupported filter column"):
        _counts(adapter, "`orders`.`status` = 'completed'")


def test_escaped_apostrophe_literals_decode_in_both_dialects() -> None:
    """Both escape spellings decode to the same value."""
    adapter = _adapter()
    row = {"country": "o'brien"}
    clickhouse = quote_sql_string_literal("o'brien", SqlDialect.clickhouse)
    postgres = quote_sql_string_literal("o'brien", SqlDialect.postgres)
    assert clickhouse == "'o\\'brien'"
    assert postgres == "'o''brien'"

    assert adapter._row_matches_filter("orders", row, f"country = {clickhouse}")
    assert adapter._row_matches_filter("orders", row, f"country = {postgres}")
    other = {"country": "obrien"}
    assert not adapter._row_matches_filter("orders", other, f"country = {clickhouse}")


def test_filter_literal_containing_an_operator_is_not_mis_split() -> None:
    """An operator INSIDE a value is part of the value, not a comparison."""
    adapter = _adapter()
    assert adapter._row_matches_filter("orders", {"status": "a<=b"}, "status = 'a<=b'")
    assert not adapter._row_matches_filter("orders", {"status": "ab"}, "status = 'a<=b'")


def test_and_inside_a_filter_literal_is_not_a_boolean_connective() -> None:
    """``'Trinidad and Tobago'`` is one value, not two atoms."""
    adapter = _adapter()
    row = {"country": "Trinidad and Tobago"}
    assert adapter._row_matches_filter("orders", row, "country = 'Trinidad and Tobago'")
    assert not adapter._row_matches_filter(
        "orders", {"country": "US"}, "country = 'Trinidad and Tobago'"
    )


def test_null_value_never_matches_any_comparison() -> None:
    """SQL three-valued logic: ``!=`` is false for a NULL column, not true."""
    adapter = _adapter()
    null_row: dict[str, object] = {"button_id": None}
    assert not adapter._row_matches_filter("events", null_row, "button_id = 'share'")
    assert not adapter._row_matches_filter("events", null_row, "button_id != 'share'")
    assert adapter._row_matches_filter("events", {"button_id": "buy_now"}, "button_id != 'share'")


def test_timestamp_condition_still_fails_loudly() -> None:
    """A compiled timestamp bound is a function call — refused, never guessed."""
    adapter = _adapter()
    fragment = "created_at >= parseDateTime64BestEffort('2026-06-01 00:00:00', 6, 'UTC')"
    with pytest.raises(WarehouseCapabilityError, match="Unsupported filter expression"):
        _counts(adapter, fragment)


@pytest.mark.parametrize("dialect", _DIALECTS)
def test_wrapped_where_subquery_matches_the_conditional_aggregate(dialect: SqlDialect) -> None:
    """The preview and collection paths agree, bucket for bucket.

    Both queries are built by the real helpers.
    """
    fact_table = _orders_fact_table()
    operand = _FactOperand(
        fact_table_id=fact_table.id,
        aggregation=MA.sum,
        measure_column="amount",
        distinct_column=None,
        row_filters=("completed",),
        filter_sql=None,
        conditions=(_FactCondition(column="status", operator="eq", value="completed"),),
    )
    preview_query = _resolve_fact_operand_query(fact_table, operand, dialect=dialect)
    _measure, batched_filter = _resolve_batch_operand(
        operand, fact_table=fact_table, allowed_columns={"amount", "status"}, dialect=dialect
    )
    assert preview_query.startswith("SELECT * FROM (")
    assert batched_filter is not None

    adapter = _adapter()
    time_from, time_to = ANCHOR - timedelta(days=10), ANCHOR
    _cols, preview_rows = adapter.get_time_bucketed_multi_aggregate(
        preview_query,
        "created_at",
        "1d",
        [AggregateSpec("_value", MA.sum, "amount")],
        time_from,
        time_to,
    )
    preview = {bucket: value for bucket, value in preview_rows}

    spec = AggregateSpec(key="rev", aggregation=MA.sum, column="amount", filter_sql=batched_filter)
    _columns, batched_rows = adapter.get_time_bucketed_multi_aggregate(
        _ORDERS_SQL, "created_at", "1d", [spec], time_from, time_to
    )
    batched = {bucket: value for bucket, value in batched_rows if value is not None}

    assert preview, "the filtered preview scan produced no buckets"
    assert set(preview) == set(batched)
    for bucket, value in preview.items():
        assert value == pytest.approx(batched[bucket]), bucket

    # ...and the filtered answer really is a strict subset of the unfiltered one,
    # so the equality above cannot be satisfied by ignoring the filter twice.
    _c, unfiltered_rows = adapter.get_time_bucketed_multi_aggregate(
        _ORDERS_SQL,
        "created_at",
        "1d",
        [AggregateSpec("_value", MA.sum, "amount")],
        time_from,
        time_to,
    )
    unfiltered = {bucket: value for bucket, value in unfiltered_rows}
    assert all(preview[bucket] < unfiltered[bucket] for bucket in preview)


def test_cte_backed_source_keeps_its_inner_where_inside_the_cte() -> None:
    """Only a depth-0 ``WHERE`` is the scan's predicate.

    A fact source may be a CTE carrying its own ``WHERE``. Mis-splitting on it
    would apply a CTE-internal predicate to the whole table, so the scanner is
    paren-depth aware and this pins it.
    """
    cte = "WITH recent AS (SELECT * FROM orders WHERE status = 'completed') SELECT * FROM recent"
    assert memory_sql._trailing_where_predicate(cte) is None

    wrapped = f"SELECT * FROM ({cte}) AS _filtered WHERE (country = 'US')"
    assert memory_sql._trailing_where_predicate(wrapped) == "(country = 'US')"


def test_the_word_where_inside_a_literal_is_not_a_clause() -> None:
    query = "SELECT * FROM orders WHERE country = 'where'"
    assert memory_sql._trailing_where_predicate(query) == "country = 'where'"
    assert memory_sql._trailing_where_predicate("SELECT * FROM orders") is None


def test_two_top_level_where_clauses_are_refused() -> None:
    """Ambiguity is refused, not resolved by picking one and hoping."""
    query = (
        "SELECT * FROM orders WHERE country = 'US' "
        "UNION ALL SELECT * FROM orders WHERE country = 'GB'"
    )
    with pytest.raises(WarehouseCapabilityError, match="two top-level WHERE"):
        memory_sql._trailing_where_predicate(query)


def test_a_value_containing_the_table_name_does_not_switch_tables() -> None:
    """Table selection reads the query, not the values inside it."""
    query = "SELECT * FROM events WHERE product_id = 'orders'"
    assert _adapter()._table_for_query(query) == "events"
