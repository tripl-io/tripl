"""Trino SQL expressions: time windows, buckets, JSON paths, text and contract tests.

The statement-free half of :class:`~tripl.core.adapters.trino.TrinoAdapter`
(and of Athena, whose engine version 3 is Trino): how Trino spells what the
statements in :mod:`~tripl.core.adapters.dialect_sql_adapter` ask for.
Everything here reads only the introspected column types (``_column_types``)
and builds SQL text; nothing runs a statement.
"""

from __future__ import annotations

from datetime import datetime

from tripl.core.adapters.base import FieldContractExpectation
from tripl.core.adapters.dialect_sql_adapter import (
    DialectSqlAdapter,
    LiteralBinder,
    double_out_of_range,
)
from tripl.core.adapters.sql_common import epoch_grid, json_path_parts
from tripl.core.adapters.trino_sql import (
    is_container_type,
    is_float_type,
    is_json_type,
    is_text_type,
    is_zoned_type,
    quote_ident,
    quote_literal,
    utc_date_literal,
    utc_timestamp_literal,
    utc_timestamp_tz_literal,
)
from tripl.core.intervals import IntervalUnit
from tripl.core.warehouse_types import ComplexKind, TimeKind, classify_complex
from tripl.json_paths import split_property_field

# ``date_trunc`` unit per interval unit, for the intervals whose count is 1.
# Weeks are left out on purpose: they go through the epoch grid anchored at
# WEEK_ORIGIN, so the bucket's anchor is stated rather than inherited.
_TRUNC_UNIT = {IntervalUnit.hour: "hour", IntervalUnit.day: "day"}

#: The zone-less epoch every bucket is counted from.
_EPOCH_NAIVE = "TIMESTAMP '1970-01-01 00:00:00.000'"

#: A JSON document as a map of its TOP-LEVEL keys; NULL for anything that is not
#: an object (an array, a scalar, JSON null).
_AS_OBJECT = "try_cast({doc} AS map(varchar, json))"


class TrinoExpressions(DialectSqlAdapter):
    """Trino's spelling of the shared statements, for one adapter's introspected columns."""

    #: Error prefix and product name in messages; Athena overrides it.
    engine_label = "Trino"

    # Trino refuses an output alias in GROUP BY.
    _GROUP_BY_ORDINAL = True

    _TIME_COLUMN_TYPES = "timestamp, timestamp with time zone or date"
    _SUB_DAY_COLUMN_TYPES = "timestamp"

    # ------------------------------------------------------------------ #
    # values and identifiers
    # ------------------------------------------------------------------ #

    def _new_params(self) -> LiteralBinder:
        return LiteralBinder(quote_literal)

    def _quote_ident(self, name: str) -> str:
        return quote_ident(name)

    # ------------------------------------------------------------------ #
    # columns and time
    # ------------------------------------------------------------------ #

    def _time_literal(self, time_column: str, value: datetime) -> str:
        """Render a UTC instant as a literal matching ``time_column``'s type family.

        Uses ``DATE`` for dates, naive UTC ``TIMESTAMP`` for zone-less columns,
        and explicit ``UTC`` ``TIMESTAMP`` for zoned or unknown column types.
        """
        if self._time_kind(time_column) is TimeKind.date:
            return utc_date_literal(value)
        type_name = self._column_types.get(time_column)
        if type_name is not None and not is_zoned_type(type_name):
            return utc_timestamp_literal(value)
        return utc_timestamp_tz_literal(value)

    def _utc_wall_clock(self, time_column: str) -> str:
        """Convert ``time_column`` to a UTC wall-clock expression.

        Zoned values shift via ``AT TIME ZONE 'UTC'`` because ``date_trunc``
        truncates in the value's own zone; DATE casts to ``timestamp(3)``.
        """
        quoted = quote_ident(self._validate_column(time_column))
        type_name = self._column_types.get(time_column, "")
        if is_zoned_type(type_name):
            return f"({quoted} AT TIME ZONE 'UTC')"
        if self._time_kind(time_column) is TimeKind.date:
            return f"CAST({quoted} AS timestamp(3))"
        return quoted

    def _bucket_expression(self, time_column: str, interval_code: str) -> str:
        """Translate an interval code into Trino ``timestamp(3)`` UTC bucket SQL.

        Buckets equal ``floor_to_bucket``; pyathena's text parser reads this precision.
        Widths other than 1h and 1d truncate to the minute and count whole seconds: a
        fraction passed through a ``double`` can round into the next bucket.
        """
        spec = self._bucket_interval(time_column, interval_code)
        moment = self._utc_wall_clock(time_column)
        if spec.count == 1 and spec.unit in _TRUNC_UNIT:
            return f"CAST(date_trunc('{_TRUNC_UNIT[spec.unit]}', {moment}) AS timestamp(3))"
        width, offset, restore = epoch_grid(interval_code)
        minute = f"CAST(date_trunc('minute', {moment}) AS timestamp(3))"
        seconds = f"date_diff('second', {_EPOCH_NAIVE}, {minute})"
        return (
            f"date_add('second', CAST(floor(CAST({seconds}{offset} AS double) / {width}) "
            f"AS bigint) * {width}{restore}, {_EPOCH_NAIVE})"
        )

    # ------------------------------------------------------------------ #
    # JSON columns
    # ------------------------------------------------------------------ #

    def _json_path_literal(self, path: str) -> str:
        """``'$["a"]["b"]'``: bracketed keys match exactly, case included."""
        return "'$" + "".join(f'["{part}"]' for part in json_path_parts(path)) + "'"

    def _document(self, column: str) -> str:
        """Return a ``json`` or ``map`` column as a ``json`` expression for path queries.

        Casts ``map`` columns to ``json`` because ``classify_complex`` routes
        maps here. Refuses ``row``, ``array``, and scalar columns.
        """
        col = self._validate_column(column)
        quoted = quote_ident(col)
        type_name = self._column_types.get(col)
        if type_name is None:
            return quoted
        kind = classify_complex(type_name)
        if kind is ComplexKind.json:
            return quoted
        if kind is ComplexKind.map:
            return f"CAST({quoted} AS json)"
        msg = (
            f"{self.engine_label}: column {column!r} has type {type_name} and holds no "
            "nested paths. Only json and map columns can be path-expanded (or a varchar "
            "column the scan parses as JSON)."
        )
        raise ValueError(msg)

    def _json_path_expression(self, column: str, path: str) -> str:
        """The value at ``path`` as JSON text — the grouped ``keep_json_value`` column.

        NULL when the path is absent, ``'null'`` for a JSON null.
        """
        doc = self._document(column)
        return f"json_format(json_extract({doc}, {self._json_path_literal(path)}))"

    def _property_value_expression(self, column: str, path: str) -> str:
        """One property as a nullable varchar: the scalar itself, NULL when absent or null.

        ``json_extract_scalar`` answers a string without its quotes and NULL for an
        object or array; those come back as their JSON text instead, the way the
        other engines render a container property.
        """
        doc = self._document(column)
        path_sql = self._json_path_literal(path)
        return (
            f"COALESCE(json_extract_scalar({doc}, {path_sql}), "
            f"NULLIF(json_format(json_extract({doc}, {path_sql})), 'null'))"
        )

    def _json_paths_expression(self, column: str) -> str:
        """A document column's top-level keys as a groupable, sorted JSON array string."""
        keys = f"map_keys({_AS_OBJECT.format(doc=self._document(column))})"
        return f"COALESCE(json_format(CAST(array_sort({keys}) AS json)), '[]')"

    def _json_object_or_null(self, quoted: str) -> str:
        """``try(json_parse(...))``, kept only when it is an object (a map of its keys)."""
        parsed = f"try(json_parse({quoted}))"
        return f"IF(try_cast({parsed} AS map(varchar, json)) IS NULL, NULL, {parsed})"

    # ------------------------------------------------------------------ #
    # text
    # ------------------------------------------------------------------ #

    def _text(self, column: str) -> str:
        """Render a column as ``varchar`` consistently with other engines.

        Uses ``format('%s', ...)`` for floats (avoiding ``1.5E0``),
        ``json_format`` for ``json``, and ``json_format(CAST(... AS json))`` for
        arrays, maps, and rows (which cannot cast to ``varchar``).
        """
        quoted = quote_ident(self._validate_column(column))
        type_name = self._column_types.get(column, "")
        if is_text_type(type_name):
            return quoted
        if is_float_type(type_name):
            return f"format('%s', {quoted})"
        if is_json_type(type_name):
            return f"json_format({quoted})"
        if is_container_type(type_name):
            return f"json_format(CAST({quoted} AS json))"
        return f"CAST({quoted} AS varchar)"

    def _string_value_expression(self, column: str) -> str:
        return f"COALESCE({self._text(column)}, '')"

    def _field_text(self, field: str) -> str:
        """A field's value as varchar: a column rendered by type, a property as is."""
        prop = split_property_field(field)
        if prop is None:
            return self._text(field)
        return self._property_value_expression(*prop)

    def _field_value_expression(self, field: str) -> str:
        return f"COALESCE({self._field_text(field)}, '')"

    def _cast_text(self, expr: str) -> str:
        return f"CAST({expr} AS varchar)"

    # ------------------------------------------------------------------ #
    # field contracts
    # ------------------------------------------------------------------ #

    def _contract_text(self, field: str) -> str:
        return self._field_value_expression(field)

    def _regex_mismatch(self, value: str, pattern: str) -> str:
        # regexp_like FINDS the pattern anywhere, like re.search.
        return f"NOT regexp_like({value}, {pattern})"

    def _out_of_range(self, value: str, expectation: FieldContractExpectation) -> str:
        # NaN compares false both ways here, as in Python: no guard is needed.
        return double_out_of_range(f"try_cast({value} AS double)", expectation)
