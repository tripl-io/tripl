"""Side-effect-free compilation of fact metric primary batch queries.

The collection worker executes the concrete adapter's
``get_time_bucketed_multi_aggregate`` method, which builds its statement with
``build_time_bucketed_multi_aggregate_sql``. This module primes a
connection-free instance of the same adapter class from the FactTable's
persisted column metadata and calls that exact builder for API disclosure.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from tripl.core.adapters.base import AggregateSpec, BaseAdapter
from tripl.core.adapters.registry import adapter_class


def _sql_adapter_class(db_type: str) -> type[BaseAdapter]:
    """The adapter class a ``db_type`` source is built with, if it builds warehouse SQL.

    A ``ValueError`` (shown as a 422) for a type with no adapter, and for one
    whose adapter keeps ``BaseAdapter``'s builder and so has no statement to
    disclose.
    """
    cls: type[BaseAdapter] | None
    try:
        cls = adapter_class(db_type)
    except ValueError:
        cls = None
    builder = BaseAdapter.build_time_bucketed_multi_aggregate_sql
    if cls is None or cls.build_time_bucketed_multi_aggregate_sql is builder:
        msg = f"Generated batch SQL is unavailable for data source type {db_type!r}"
        raise ValueError(msg)
    return cls


def compile_time_bucketed_multi_aggregate_sql(
    *,
    db_type: str,
    base_query: str,
    time_column: str,
    interval: str,
    specs: list[AggregateSpec],
    time_from: datetime,
    time_to: datetime,
    column_types: Mapping[str, str],
    limit: int = 100000,
) -> tuple[list[str], str]:
    """Compile the primary batch SQL using stored ``column_types`` without connecting.

    Primes the concrete adapter class so identifier allowlists and type-directed
    bucketing/literals match collection without querying the warehouse.
    """
    adapter = _sql_adapter_class(db_type).primed(column_types)
    return adapter.build_time_bucketed_multi_aggregate_sql(
        base_query,
        time_column,
        interval,
        specs,
        time_from,
        time_to,
        limit=limit,
    )
