"""Case-insensitive classification of warehouse column types across dialects.

Warehouses differ in both spelling and casing (ClickHouse ``JSON``/``Map``,
BigQuery ``JSON``/``RECORD``, PostgreSQL lowercase ``json``/``jsonb``). All
classifiers normalize case and unwrap ClickHouse ``Nullable``/``LowCardinality``
wrappers before matching.
"""

from __future__ import annotations

import re
from enum import StrEnum

#: ``Nullable(JSON)``, ``LowCardinality(String)`` — strip ClickHouse's decorations
#: down to the type that actually matters.
_CH_WRAPPER_RE = re.compile(r"^(?:Nullable|LowCardinality)\((.*)\)$")


class ComplexKind(StrEnum):
    """How a column's nested values must be addressed."""

    #: Schemaless document: paths are discovered from the data (CH ``JSON``,
    #: BigQuery ``JSON``, PostgreSQL ``json``/``jsonb``).
    json = "json"
    #: Fixed nested schema: paths come from the declared schema, not the rows
    #: (BigQuery ``RECORD``/``STRUCT``, ClickHouse ``Tuple``).
    struct = "struct"
    #: Key/value container (ClickHouse ``Map``, Databricks ``map<>``, Trino ``map(...)``).
    map = "map"


class TimeKind(StrEnum):
    """What a time column represents, which decides how it can be bucketed."""

    #: An absolute instant. Bucketable and comparable against a UTC literal.
    timestamp = "timestamp"
    #: Wall-clock date+time with no zone. Bucketable, but the literal must be
    #: zone-less too, or the warehouse rejects the comparison.
    datetime = "datetime"
    #: Date only. Bucketable at 1d/1w; finer intervals are meaningless.
    date = "date"
    #: Time-of-day, or a type we cannot bucket. Must be rejected at configuration
    #: time with an actionable error, not at collection time inside a worker.
    unsupported = "unsupported"


def _normalize(type_name: str) -> str:
    """Lowercase, and unwrap ClickHouse's Nullable/LowCardinality decorations."""
    stripped = type_name.strip()
    match = _CH_WRAPPER_RE.match(stripped)
    while match:
        stripped = match.group(1).strip()
        match = _CH_WRAPPER_RE.match(stripped)
    return stripped.lower()


def _is_array(normalized: str) -> bool:
    """Return whether a normalized type name has PostgreSQL's ``[]`` array suffix.

    The classifiers test prefixes, so ``jsonb[]`` would otherwise pass as ``jsonb``.
    ClickHouse ``Array(...)`` matches no prefix. BigQuery reports a REPEATED column by
    its element type, so its adapter must track REPEATED itself.
    """
    return normalized.endswith("[]")


def classify_complex(type_name: str) -> ComplexKind | None:
    """Classify a column as a complex nested type, or ``None`` if scalar.

    Case-insensitive across ClickHouse, BigQuery, PostgreSQL, Databricks,
    Snowflake, and Trino. Rejects ``[]`` arrays first so PostgreSQL ``jsonb[]``
    is treated as an opaque scalar instead of failing a ``::jsonb`` path walk.
    """
    name = _normalize(type_name)
    if _is_array(name):
        return None
    if name.startswith(("json", "object(")) or name in ("variant", "object"):
        # Covers CH `JSON`/`Object('json')`, BQ `JSON`, PG `json`/`jsonb`, and the
        # Databricks/Snowflake `variant` document and Snowflake's semi-structured
        # `object`. Exact for `variant` and `object`: ClickHouse's
        # `Variant(T1, T2)` is a tagged union of scalars, not a document.
        return ComplexKind.json
    if name.startswith(("record", "struct", "tuple(")):
        # `struct<...>` is how Databricks spells a STRUCT.
        return ComplexKind.struct
    if name.startswith(("map(", "map<")):
        # ClickHouse `Map(K, V)`, Databricks `map<k,v>`, Trino `map(k, v)`. Athena
        # reports a bare `map`, which matches nothing here: it stays a value.
        return ComplexKind.map
    return None


def is_complex_type(type_name: str) -> bool:
    """Whether a column holds nested values that need path extraction."""
    return classify_complex(type_name) is not None


def is_string_type(type_name: str) -> bool:
    """Return whether a column holds plain text eligible for ``json_string_columns``.

    Matches ClickHouse ``String``/``FixedString(N)``, BigQuery/Databricks/Snowflake
    ``STRING``, and Trino/Athena ``varchar``/``varchar(n)``. PostgreSQL ``varchar``
    also matches here and is refused by ``core.json_string_columns``.
    """
    name = _normalize(type_name)
    return (
        name == "string"
        or name.startswith("fixedstring(")
        or name == "varchar"
        or name.startswith("varchar(")
    )


def classify_time(type_name: str) -> TimeKind:
    """Classify a column's suitability as a scan or metric time column.

    Returns :attr:`TimeKind.unsupported` for date-less time types (BigQuery
    ``TIME``, PostgreSQL ``time``/``timetz``) and ``[]`` array types (such as
    ``timestamptz[]``) so invalid time columns fail at config time, not in a worker.
    """
    name = _normalize(type_name)
    if _is_array(name):
        return TimeKind.unsupported
    # Order matters: `timestamptz` must be seen before the bare `time` fallthrough,
    # and `datetime64(3)` before `date`.
    if name.startswith("timestamp"):
        return TimeKind.timestamp
    if name.startswith("datetime"):
        # ClickHouse DateTime/DateTime64 are absolute instants (they carry a
        # timezone); BigQuery DATETIME is a zone-less wall clock. The dialect
        # adapter decides the literal form — both are bucketable.
        return TimeKind.datetime
    if name.startswith("date"):
        # `date`, `Date32`.
        return TimeKind.date
    return TimeKind.unsupported
