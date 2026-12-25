"""The query engine for a warehouse whose rows are Python dicts.

:class:`InMemorySqlAdapter` implements the adapter contract over the rows and
columns its subclass supplies (``_rows_for_table``, ``_columns_for_table``):
the demo warehouse's in-memory engine
(:class:`~tripl.core.adapters.demo_memory.DemoMemoryAdapter`) is the one source.

Aggregation follows the STRUCTURED parameters (window, columns, aggregation,
``AggregateSpec`` list, ``values_limit``). Three things are read out of
``base_query``: the table (a query that mentions ``orders`` reads orders, any
other reads events), a bare projected column list, and the ``WHERE``
predicates. The predicates matter because the per-metric fact collector delivers
a row filter by WRAPPING the source, ``SELECT * FROM (<source>) AS _filtered
WHERE <combined>``, while the batched path sends ``AggregateSpec.filter_sql``:
both must give the same number.

Anything the engine cannot evaluate faithfully raises
:class:`~tripl.core.adapters.errors.WarehouseCapabilityError`; it never answers a
different question. It opens no socket and has no query timer.
"""

from __future__ import annotations

import abc
import re
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import ClassVar, NamedTuple

from tripl.core.adapters.base import (
    AggregateSpec,
    BaseAdapter,
    ColumnInfo,
)
from tripl.core.adapters.errors import WarehouseCapabilityError
from tripl.core.adapters.measure_validator import coerce_aggregation, requires_measure
from tripl.core.adapters.sql_common import IDENTIFIER_RE
from tripl.core.bucketing import floor_to_bucket, to_utc
from tripl.json_paths import split_property_field
from tripl.models.domain_enums import MetricAggregation

# ``SELECT <projection> FROM ...`` — the only projection shape recognized.
_SELECT_LIST_RE = re.compile(r"^\s*select\s+(.+?)\s+from\b", re.IGNORECASE | re.DOTALL)
# Aggregate / join / function tokens that make a query more than a plain table
# scan. Any such token in a query that is NOT the recognized sql-metric shape is a
# capability boundary — we refuse rather than guess.
_NON_SCAN_RE = re.compile(
    r"\b(group\s+by|having|join|union|distinct)\b"
    r"|\b(count|sum|avg|min|max|uniq|tostartof\w*)\s*\(",
    re.IGNORECASE,
)


def _projection_columns(base_query: str) -> tuple[str, ...] | None:
    """The explicit column list a query projects, or ``None`` for "everything".

    Only a bare comma-separated identifier list is recognized; ``*``, expressions
    and aliases fall back to the full table.
    """
    match = _SELECT_LIST_RE.match(base_query)
    if match is None:
        return None
    items = [item.strip() for item in match.group(1).split(",")]
    if not items or any(not IDENTIFIER_RE.match(item) for item in items):
        return None
    return tuple(items)


# --- reading SQL text: string literals, identifiers, operators, WHERE ---------
#
# Named and free-text row filters are user text, so both the double-quote /
# doubled-quote spelling (PostgreSQL, what the collector compiles for a demo
# source) and the back-tick / backslash one are read.

_LITERAL_MASK_CHAR = "\x00"

#: The escape sequences ``measure_validator.quote_sql_string_literal`` emits for
#: the backslash dialects. Anything else is refused rather than decoded: mapping
#: an unknown ``\x`` to a bare ``x`` would silently mis-read ``'C:\temp'``, which
#: ClickHouse reads as ``C:<TAB>emp``, and this module never answers a filter it
#: cannot evaluate faithfully.
_BACKSLASH_ESCAPES: dict[str, str] = {"\\": "\\", "'": "'", "n": "\n", "r": "\r"}

#: Comparison operators, longest match first at a given position so ``!=`` can
#: never be split as ``=`` and ``<=`` never as ``<``.
_FILTER_OPERATORS: tuple[str, ...] = ("!=", "<>", ">=", "<=", "=", ">", "<")

_WHERE_KEYWORD = "where"


def _string_literal_end(text: str, start: int) -> int:
    """Index just past the single-quoted literal that begins at ``text[start]``.

    Both escape conventions are honoured: ``\\'`` (what
    ``quote_sql_string_literal`` emits for ClickHouse / BigQuery) and ``''``
    (PostgreSQL, and what a hand-written free-text filter may carry). Accepting
    both means ``'a''b'`` and ``'a\\'b'`` denote the same value here, which is the
    intended trade for reading user text of unknown provenance.
    """
    index = start + 1
    length = len(text)
    while index < length:
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == "'":
            if index + 1 < length and text[index + 1] == "'":
                index += 2
                continue
            return index + 1
        index += 1
    msg = "Unterminated string literal in SQL text"
    raise WarehouseCapabilityError(msg)


def _decode_string_literal(token: str) -> str:
    """Decode ONE complete single-quoted SQL literal to the value it denotes.

    A single left-to-right pass: chained ``.replace()`` calls decode a value
    ending in a backslash wrongly.
    """
    if not token.startswith("'") or _string_literal_end(token, 0) != len(token):
        msg = f"Unsupported filter literal: {token!r}"
        raise WarehouseCapabilityError(msg)
    decoded: list[str] = []
    index = 1
    end = len(token) - 1
    while index < end:
        char = token[index]
        if char == "\\":
            # ``_string_literal_end`` consumed this pair, so index + 1 <= end.
            escape = _BACKSLASH_ESCAPES.get(token[index + 1])
            if escape is None:
                msg = f"Unsupported escape sequence in filter literal: {token!r}"
                raise WarehouseCapabilityError(msg)
            decoded.append(escape)
            index += 2
            continue
        if char == "'":
            # The scanner proved the only unpaired quote is the final character,
            # so a quote here is the first half of a ``''`` pair.
            decoded.append("'")
            index += 2
            continue
        decoded.append(char)
        index += 1
    return "".join(decoded)


def _mask_string_literals(text: str) -> str:
    """A same-length copy of ``text`` with every string literal blanked out.

    Position-preserving, so a caller finds parentheses, operators and keywords on
    the MASK and slices the ORIGINAL at the same indices: ``AND`` inside
    ``country = 'Trinidad and Tobago'`` is not a connective.
    """
    out: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        if text[index] != "'":
            out.append(text[index])
            index += 1
            continue
        end = _string_literal_end(text, index)
        out.append(_LITERAL_MASK_CHAR * (end - index))
        index = end
    return "".join(out)


def _has_word_boundaries(text: str, start: int, end: int) -> bool:
    """True when ``text[start:end]`` is not glued to an identifier character."""
    before = text[start - 1] if start > 0 else " "
    after = text[end] if end < len(text) else " "
    return not (before.isalnum() or before == "_") and not (after.isalnum() or after == "_")


def _filter_identifier(raw: str) -> str:
    """Strip ONE layer of identifier quoting (back-ticks or double quotes).

    The caller checks the result against the table's columns, so a dot-qualified
    ``` `t`.`col` ``` survives as a name no table has, and is refused.
    """
    text = raw.strip()
    for quote in ("`", '"'):
        if len(text) >= 2 and text[0] == quote and text[-1] == quote:
            return text[1:-1]
    return text


def _split_comparison(atom: str) -> tuple[str, str, str]:
    """Split one filter atom into ``(left, operator, right)``.

    The search runs over the literal mask, so an operator character inside a
    value is invisible and the first operator at quote depth zero wins. A
    parenthesis outside a literal means the atom is not a plain column/literal
    comparison — a subquery, or the ``parseDateTime64BestEffort(...)`` a
    timestamp condition compiles to — and is refused here rather than guessed at.
    """
    masked = _mask_string_literals(atom)
    if "(" in masked or ")" in masked:
        msg = f"Unsupported filter expression: {atom!r}"
        raise WarehouseCapabilityError(msg)
    for index in range(len(masked)):
        for operator in _FILTER_OPERATORS:
            if masked.startswith(operator, index):
                right = atom[index + len(operator) :]
                return atom[:index].strip(), operator, right.strip()
    msg = f"Unsupported filter expression: {atom!r}"
    raise WarehouseCapabilityError(msg)


#: Clauses after a ``WHERE`` that change no row: this engine applies its own order
#: and its own cap (the ``limit`` argument) to every answer.
_TRAILING_CLAUSES_IGNORED: frozenset[str] = frozenset({"order", "limit", "offset", "fetch"})

#: REFUSED clauses reshape the row set — grouping, filtering groups, or combining
#: statements — so evaluating the predicate and dropping them would answer a
#: different question. They are refused BY NAME, so the message says what to
#: change.
_TRAILING_CLAUSES_REFUSED: frozenset[str] = frozenset(
    {"group", "having", "window", "qualify", "union", "intersect", "except"}
)
_TRAILING_CLAUSES: frozenset[str] = _TRAILING_CLAUSES_IGNORED | _TRAILING_CLAUSES_REFUSED
_CLAUSE_NAMES: dict[str, str] = {"group": "GROUP BY"}

#: One SQL word, matched on the lower-cased literal mask.
_SQL_WORD_RE = re.compile(r"(?<![a-z0-9_])[a-z_][a-z0-9_]*")

#: ``SELECT <projection> FROM (`` at the very start of a statement — the shape
#: ``_fact_conditions._resolve_fact_operand_query`` wraps a fact source in, and
#: the one every warehouse adapter wraps ``base_query`` in too. Matched on the
#: literal mask, lower-cased; the projection may contain neither a parenthesis
#: nor a second ``FROM``, so a function call or an earlier statement (``… UNION
#: SELECT * FROM (``) is not mistaken for this shape.
_DERIVED_SOURCE_RE = re.compile(r"\s*select\s+(?:(?!\bfrom\b)[^()])*\bfrom\s*\(")

#: ``WITH <name> AS (`` at the very start of a statement: a single CTE whose body
#: is then read by a plain ``SELECT … FROM <name>``.
_CTE_SOURCE_RE = re.compile(r"\s*with\s+([a-z_][a-z0-9_]*)\s+as\s*\(")

#: What may follow a derived source's closing parenthesis (or the CTE's
#: ``FROM <name>``): an optional alias, then the end of the statement or a
#: clause this module reads. Anything else — a JOIN, a comma, a second source —
#: is not the single-source shape and falls through to the refusal below.
_SOURCE_TAIL_RE = re.compile(
    r"\s*(?:as\s+)?(?:[a-z_][a-z0-9_]*)?\s*"
    r"(?:\Z|(?=(?:where|order|limit|offset|fetch|group|having|window|qualify)\b))"
)


def _matching_paren(masked: str, open_index: int) -> int | None:
    """Index of the ``)`` closing the ``(`` at ``masked[open_index]``, or ``None``."""
    depth = 0
    for index in range(open_index, len(masked)):
        char = masked[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
    return None


def _single_source_span(masked: str) -> tuple[int, int] | None:
    """The ``[start, end)`` span of the ONE inner statement ``masked`` reads from.

    Two shapes, both of which really reach this adapter: ``SELECT * FROM
    (<inner>) AS alias [WHERE …]`` (the per-metric fact wrapper, and every
    ``_src`` wrapper) and ``WITH name AS (<inner>) SELECT * FROM name [WHERE …]``
    (a CTE-backed fact table). ``None`` for anything else, including a CTE list
    of more than one entry.
    """
    lowered = masked.lower()
    derived = _DERIVED_SOURCE_RE.match(lowered)
    if derived is not None:
        open_index = derived.end() - 1
        close = _matching_paren(masked, open_index)
        if close is not None and _SOURCE_TAIL_RE.match(lowered, close + 1):
            return open_index + 1, close
        return None
    cte = _CTE_SOURCE_RE.match(lowered)
    if cte is None:
        return None
    open_index = cte.end() - 1
    close = _matching_paren(masked, open_index)
    if close is None:
        return None
    reader = rf"\s*select\s+(?:(?!\bfrom\b)[^()])*\bfrom\s+{re.escape(cte.group(1))}\b"
    body = re.compile(reader).match(lowered, close + 1)
    if body is None or not _SOURCE_TAIL_RE.match(lowered, body.end()):
        return None
    return open_index + 1, close


def _where_predicates(base_query: str) -> list[str]:
    """Every ``WHERE`` predicate that narrows the rows ``base_query`` reads.

    The outer statement's own top-level predicate, ANDed (by the caller) with
    the predicates of the single inner statement it reads from, recursively: the
    per-metric fact path wraps the fact table's stored SQL, which puts the fact
    table's OWN ``WHERE`` at paren depth 1.

    A ``WHERE`` at depth >= 1 outside that one recognised inner statement (a
    subquery in the projection, a join, a CTE list) is REFUSED: the rows without
    it would answer a different question silently.
    """
    masked = _mask_string_literals(base_query)
    span = _single_source_span(masked)
    predicates: list[str] = []
    if span is not None:
        predicates.extend(_where_predicates(base_query[span[0] : span[1]]))
    lowered = masked.lower()
    depth = 0
    for index, char in enumerate(masked):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif (
            depth > 0
            and (span is None or not span[0] <= index < span[1])
            and lowered.startswith(_WHERE_KEYWORD, index)
            and _has_word_boundaries(masked, index, index + len(_WHERE_KEYWORD))
        ):
            msg = (
                "The in-memory warehouse cannot evaluate a WHERE clause nested inside a "
                "subquery it does not read from; use a plain table scan, a single "
                "SELECT * FROM (...) wrapper, or a single CTE"
            )
            raise WarehouseCapabilityError(msg)
    own = _trailing_where_predicate(base_query)
    if own is not None:
        predicates.append(own)
    return predicates


def _trailing_where_predicate(base_query: str) -> str | None:
    """The top-level ``WHERE`` predicate of ``base_query``, or ``None``.

    Depth-aware over parentheses and blind to string literals. It ends at the
    first top-level clause keyword after it. More than one ``WHERE`` at depth 0
    is refused: that is a set operation this engine does not model.
    """
    masked = _mask_string_literals(base_query)
    lowered = masked.lower()
    depth_at: list[int] = []
    depth = 0
    for char in masked:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        depth_at.append(depth)
    positions: list[int] = []
    clause_after: tuple[int, str] | None = None
    # Whole words only, found on the mask, so neither a value (``'order'``) nor
    # a longer identifier (``order_id``) can end the predicate.
    for match in _SQL_WORD_RE.finditer(lowered):
        index = match.start()
        if depth_at[index] != 0:
            continue
        word = match.group(0)
        if word == _WHERE_KEYWORD:
            positions.append(index)
        elif positions and clause_after is None and word in _TRAILING_CLAUSES:
            clause_after = (index, word)
    if not positions:
        return None
    if len(positions) > 1:
        msg = "The in-memory warehouse cannot evaluate a query with two top-level WHERE clauses"
        raise WarehouseCapabilityError(msg)
    predicate_end = len(base_query)
    if clause_after is not None:
        clause_index, clause = clause_after
        if clause in _TRAILING_CLAUSES_REFUSED:
            msg = (
                "The in-memory warehouse cannot evaluate a query with a "
                f"{_CLAUSE_NAMES.get(clause, clause.upper())} clause after its WHERE; it "
                "only reads plain table scans"
            )
            raise WarehouseCapabilityError(msg)
        predicate_end = clause_index
    predicate = base_query[positions[0] + len(_WHERE_KEYWORD) : predicate_end].strip()
    if not predicate:
        msg = "The in-memory warehouse cannot evaluate an empty WHERE clause"
        raise WarehouseCapabilityError(msg)
    return predicate


def _normalize_sql(statement: str) -> str:
    """Lower-cased, whitespace-collapsed, ``;``-free form of a statement."""
    return re.sub(r"\s+", " ", statement.strip().rstrip(";").strip()).lower()


def _bval(value: object) -> str:
    """String form of a breakdown value, mirroring ``ifNull(toString(x), '')``."""
    return "" if value is None else str(value)


class JsonLayout(NamedTuple):
    """The JSON part of a grouping key, laid out as the SQL adapters return it.

    ``columns`` are the JSON columns grouped by document shape, ``value_names``
    the ``<column>.<path>`` values grouped by, and ``values`` a row's key part
    for both, in that order. This warehouse has no JSON column, so it uses
    :data:`_NO_JSON`; an engine over a dataset that has one supplies its own.
    """

    columns: list[str]
    value_names: list[str]
    values: Callable[[dict[str, object]], tuple[object, ...]]


def _no_json_values(row: dict[str, object]) -> tuple[object, ...]:
    return ()


_NO_JSON = JsonLayout(columns=[], value_names=[], values=_no_json_values)


class InMemorySqlAdapter(BaseAdapter):
    """Answers the adapter contract from rows a subclass supplies."""

    #: Columns that hold a JSON document; every other one is a scalar.
    _json_column_names: ClassVar[frozenset[str]] = frozenset()

    # -- schema / preview --------------------------------------------------

    def get_columns(self, base_query: str) -> list[ColumnInfo]:
        table = self._table_for_query(base_query)
        return [
            ColumnInfo(name=name, type_name=type_name, is_nullable=True)
            for name, type_name in self._columns_for_query(base_query, table)
        ]

    def get_preview_rows(
        self,
        base_query: str,
        limit: int = 10,
        *,
        time_column: str | None = None,
        time_from: datetime | None = None,
        time_to: datetime | None = None,
    ) -> tuple[list[str], list[tuple[object, ...]]]:
        self._reject_unsupported_scan(base_query)

        table = self._table_for_query(base_query)
        column_names = [name for name, _ in self._columns_for_query(base_query, table)]
        if time_column is not None:
            self._validate_table_column(table, time_column)
        rows = self._window_scan(base_query, table, time_column, time_from, time_to)
        order_key = time_column or column_names[0]
        rows = sorted(rows, key=lambda row: _bval(row.get(order_key)))
        capped = rows[: max(int(limit), 0)]
        out = [tuple(row.get(name) for name in column_names) for row in capped]
        return column_names, out

    # -- full (untimed) breakdown -----------------------------------------

    def get_full_breakdown(
        self,
        base_query: str,
        regular_columns: list[str],
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None = None,
        time_column: str | None = None,
        time_from: datetime | None = None,
        time_to: datetime | None = None,
        limit: int = 50000,
    ) -> tuple[list[str], list[str], list[str], list[tuple[object, ...]]]:
        self._reject_json(json_columns)
        table = self._table_for_query(base_query)
        reg = [self._validate_table_column(table, column) for column in regular_columns]
        if time_column is not None:
            self._validate_table_column(table, time_column)
        layout = self._json_layout(table, json_columns, json_value_paths)
        windowed = self._window_scan(base_query, table, time_column, time_from, time_to)
        counts: dict[tuple[object, ...], int] = {}
        for row in windowed:
            key = (*tuple(row.get(column) for column in reg), *layout.values(row))
            counts[key] = counts.get(key, 0) + 1
        items = sorted(counts.items(), key=lambda kv: (-kv[1], tuple(_bval(v) for v in kv[0])))
        out = [(*key, count) for key, count in items[: max(int(limit), 0)]]
        return reg, layout.columns, layout.value_names, out

    # -- time-bucketed counts ---------------------------------------------

    def get_time_bucketed_counts(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        regular_columns: list[str],
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None,
        time_from: datetime,
        time_to: datetime,
        limit: int = 100000,
    ) -> tuple[list[str], list[str], list[tuple[object, ...]]]:
        self._reject_json(json_columns)
        table = self._table_for_query(base_query)
        reg = [self._validate_table_column(table, column) for column in regular_columns]
        self._validate_table_column(table, time_column)
        layout = self._json_layout(table, json_columns, json_value_paths)
        groups = self._bucket_groups(
            base_query, table, time_column, interval, reg, time_from, time_to, layout
        )
        out: list[tuple[object, ...]] = []
        for (bucket, *values), members in self._sorted_items(groups):
            out.append((bucket, *values, len(members)))
        return [*reg, *layout.columns], layout.value_names, out[: max(int(limit), 0)]

    def get_time_bucketed_breakdown_counts_multi(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        breakdown_columns: list[str],
        regular_columns: list[str],
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None,
        time_from: datetime,
        time_to: datetime,
        values_limit: int | None = None,
        limit: int = 100000,
    ) -> tuple[list[str], list[str], list[tuple[object, ...]]]:
        self._reject_json(json_columns)
        self._reject_property_breakdowns(breakdown_columns)
        if not breakdown_columns:
            return [], [], []
        table = self._table_for_query(base_query)
        reg = [self._validate_table_column(table, column) for column in regular_columns]
        self._validate_table_column(table, time_column)
        breakdowns = [
            self._validate_breakdown_column(table, column) for column in breakdown_columns
        ]
        layout = self._json_layout(table, json_columns, json_value_paths)
        windowed = self._window_scan(base_query, table, time_column, time_from, time_to)
        out: list[tuple[object, ...]] = []
        for breakdown in breakdowns:
            top = self._ranked_top_values(
                base_query, table, time_column, windowed, breakdown, values_limit
            )
            groups: dict[tuple[object, ...], list[dict[str, object]]] = {}
            for row in windowed:
                bucket = self._bucket_start(row[time_column], interval)
                value, is_other = self._fold(top, self._breakdown_text(row, breakdown))
                key = (
                    bucket,
                    value,
                    is_other,
                    *tuple(row.get(column) for column in reg),
                    *layout.values(row),
                )
                groups.setdefault(key, []).append(row)
            for key, members in self._sorted_breakdown_items(groups):
                k_bucket, k_value, k_is_other, *k_values = key
                out.append((k_bucket, breakdown, k_value, k_is_other, *k_values, len(members)))
        out.sort(key=lambda row: (row[0], row[1], row[2]))
        return [*reg, *layout.columns], layout.value_names, out[: max(int(limit), 0)]

    # -- time-bucketed aggregates -----------------------------------------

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
        self._reject_json(json_columns)
        table = self._table_for_query(base_query)
        reg = [self._validate_table_column(table, column) for column in regular_columns]
        self._validate_table_column(table, time_column)
        measure = self._validate_measure(table, agg_fn, measure_column)
        layout = self._json_layout(table, json_columns, json_value_paths)
        groups = self._bucket_groups(
            base_query, table, time_column, interval, reg, time_from, time_to, layout
        )
        out: list[tuple[object, ...]] = []
        for (bucket, *values), members in self._sorted_items(groups):
            out.append((bucket, *values, self._aggregate(members, agg_fn, measure)))
        return [*reg, *layout.columns], layout.value_names, out[: max(int(limit), 0)]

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
        self._reject_json(json_columns)
        table = self._table_for_query(base_query)
        reg = [self._validate_table_column(table, column) for column in regular_columns]
        self._validate_table_column(table, time_column)
        breakdown = self._validate_table_column(table, breakdown_column)
        measure = self._validate_measure(table, agg_fn, measure_column)
        layout = self._json_layout(table, json_columns, json_value_paths)
        windowed = self._window_scan(base_query, table, time_column, time_from, time_to)
        top = self._ranked_top_values(
            base_query, table, time_column, windowed, breakdown, values_limit
        )
        groups: dict[tuple[object, ...], list[dict[str, object]]] = {}
        for row in windowed:
            bucket = self._bucket_start(row[time_column], interval)
            value, is_other = self._fold(top, self._breakdown_text(row, breakdown))
            # The breakdown's own regular-column slot carries the FOLDED value,
            # so it adds nothing to the group key: see
            # BaseAdapter.get_time_bucketed_aggregate_breakdown for why the raw
            # value may not be part of it. The three SQL adapters make the same
            # substitution and are guaranteed to make it, because they reject a
            # breakdown that is not also in ``regular_columns``; this adapter
            # does not, so here ``reg`` may simply never contain it.
            key = (
                bucket,
                value,
                is_other,
                *tuple(value if column == breakdown else row.get(column) for column in reg),
                *layout.values(row),
            )
            groups.setdefault(key, []).append(row)
        out: list[tuple[object, ...]] = []
        for key, members in self._sorted_breakdown_items(groups):
            k_bucket, k_value, k_is_other, *k_values = key
            aggregate = self._aggregate(members, agg_fn, measure)
            out.append((k_bucket, k_value, k_is_other, *k_values, aggregate))
        return [*reg, *layout.columns], layout.value_names, out[: max(int(limit), 0)]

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
        table = self._table_for_query(base_query)
        self._validate_table_column(table, time_column)
        windowed = self._window_scan(base_query, table, time_column, time_from, time_to)
        buckets: dict[datetime, list[dict[str, object]]] = {}
        for row in windowed:
            buckets.setdefault(self._bucket_start(row[time_column], interval), []).append(row)
        column_names = ["bucket", *[spec.key for spec in specs]]
        out: list[tuple[object, ...]] = []
        for bucket in sorted(buckets):
            members = buckets[bucket]
            out.append((bucket, *[self._spec_value(table, spec, members) for spec in specs]))
        return column_names, out[: max(int(limit), 0)]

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
        table = self._table_for_query(base_query)
        self._validate_table_column(table, time_column)
        breakdown = self._validate_table_column(table, breakdown_column)
        windowed = self._window_scan(base_query, table, time_column, time_from, time_to)
        top = self._ranked_top_values(
            base_query, table, time_column, windowed, breakdown, values_limit
        )
        groups: dict[tuple[datetime, str, int], list[dict[str, object]]] = {}
        for row in windowed:
            bucket = self._bucket_start(row[time_column], interval)
            value, is_other = self._fold(top, self._breakdown_text(row, breakdown))
            groups.setdefault((bucket, value, is_other), []).append(row)
        column_names = ["bucket", "breakdown_value", "is_other", *[spec.key for spec in specs]]
        out: list[tuple[object, ...]] = []
        for (bucket, value, is_other), members in sorted(
            groups.items(), key=lambda kv: (kv[0][0], kv[0][1])
        ):
            spec_values = [self._spec_value(table, spec, members) for spec in specs]
            out.append((bucket, value, is_other, *spec_values))
        return column_names, out[: max(int(limit), 0)]

    # -- internals ---------------------------------------------------------

    @abc.abstractmethod
    def _columns_for_table(self, table: str) -> tuple[tuple[str, str], ...]:
        """``(name, type name)`` of every column of ``table``, in table order."""

    def _columns_for_query(self, base_query: str, table: str) -> tuple[tuple[str, str], ...]:
        """Columns the query actually projects, in table order.

        An unrecognized or ``*`` projection — and one that names no known column
        — yields the full table, so the adapter never silently returns nothing.
        """
        columns = self._columns_for_table(table)
        projection = _projection_columns(base_query)
        if projection is None:
            return columns
        selected = {name.casefold() for name in projection}
        projected = tuple(column for column in columns if column[0].casefold() in selected)
        return projected or columns

    @abc.abstractmethod
    def _rows_for_table(
        self,
        table: str,
        time_column: str | None,
        time_from: datetime | None,
        time_to: datetime | None,
    ) -> list[dict[str, object]]:
        """The table's rows. The window is a hint: ``_windowed_rows`` applies it."""

    def _iter_scan(
        self,
        base_query: str,
        table: str,
        time_column: str | None,
        time_from: datetime,
        time_to: datetime,
    ) -> Iterable[dict[str, object]]:
        """``_window_scan`` read once; a source that generates rows can stream them."""
        return self._window_scan(base_query, table, time_column, time_from, time_to)

    def _window_scan(
        self,
        base_query: str,
        table: str,
        time_column: str | None,
        time_from: datetime | None,
        time_to: datetime | None,
    ) -> list[dict[str, object]]:
        """``_scan_rows`` narrowed to ``[time_from, time_to)`` on ``time_column``."""
        return self._windowed_rows(
            self._scan_rows(base_query, table, time_column, time_from, time_to),
            time_column,
            time_from,
            time_to,
        )

    def _scan_rows(
        self,
        base_query: str,
        table: str,
        time_column: str | None = None,
        time_from: datetime | None = None,
        time_to: datetime | None = None,
    ) -> list[dict[str, object]]:
        """The table's rows, narrowed by every ``WHERE`` in ``base_query``.

        The one seam the table-scan methods read through, so a row filter gives the
        same rows whether it arrives as ``AggregateSpec.filter_sql`` or as a wrapper
        around the fact SQL.
        """
        rows = self._rows_for_table(table, time_column, time_from, time_to)
        predicates = _where_predicates(base_query)
        if not predicates:
            return rows
        return [
            row
            for row in rows
            if all(self._row_matches_filter(table, row, predicate) for predicate in predicates)
        ]

    def _table_for_query(self, base_query: str) -> str:
        # Table selection is one of the three things parsed out of base_query: a
        # query mentioning ``orders`` reads orders, everything else reads events.
        # The search runs over the literal mask so a VALUE that happens to contain
        # the word (``WHERE product_id = 'orders'``) cannot switch the table out
        # from under an events query.
        if re.search(r"\borders\b", _mask_string_literals(base_query), re.IGNORECASE):
            return "orders"
        return "events"

    def _column_names(self, table: str) -> frozenset[str]:
        """Every column ``table`` has: the allowlist both column gates answer to."""
        return frozenset(name for name, _ in self._columns_for_table(table))

    def _validate_table_column(self, table: str, name: str) -> str:
        """Hold a STRUCTURED column parameter to the table's columns.

        Raises ``ValueError``, the contract for a parameter the
        CALLER supplied positionally (a time / measure / breakdown column). A name
        parsed out of free-text SQL goes through ``_filter_column`` instead and
        raises the capability error, because there the adapter is declining to
        read something, not rejecting an argument.
        """
        if not IDENTIFIER_RE.match(name):
            msg = f"Invalid column name: {name!r}"
            raise ValueError(msg)
        if name not in self._column_names(table):
            msg = f"Column {name!r} not found in {table} query result"
            raise ValueError(msg)
        return name

    def _filter_column(self, table: str, raw: str) -> str:
        """Resolve a column named inside a WHERE fragment, or refuse.

        An unknown name must not read as ``None`` on every row: the filter would
        match nothing and the metric would collect NULL for every bucket.
        """
        name = _filter_identifier(raw)
        if name not in self._column_names(table):
            msg = f"Unsupported filter column: {raw!r}"
            raise WarehouseCapabilityError(msg)
        return name

    def _validate_measure(
        self, table: str, agg_fn: MetricAggregation, measure_column: str | None
    ) -> str | None:
        if requires_measure(agg_fn):
            if measure_column is None:
                msg = f"aggregation {coerce_aggregation(agg_fn).value!r} requires a measure column"
                raise ValueError(msg)
            return self._validate_table_column(table, measure_column)
        # ``count`` ignores any measure column.
        return None

    def _reject_json(self, json_columns: list[str]) -> None:
        unknown = [column for column in json_columns if column not in self._json_column_names]
        if unknown:
            msg = f"Not a JSON column of this warehouse: {', '.join(unknown)}"
            raise WarehouseCapabilityError(msg)

    def _json_layout(
        self,
        table: str,
        json_columns: list[str],
        json_value_paths: dict[str, list[str]] | None,
    ) -> JsonLayout:
        """How the JSON columns group rows; none here (``_reject_json`` refused them)."""
        return _NO_JSON

    def _reject_property_breakdowns(self, breakdown_columns: list[str]) -> None:
        """Refuse a property breakdown (``<json_column>.<path>``) of a non-JSON column."""
        properties = [split_property_field(column) for column in breakdown_columns]
        self._reject_json([prop[0] for prop in properties if prop is not None])

    def _windowed_rows(
        self,
        rows: list[dict[str, object]],
        time_column: str | None,
        time_from: datetime | None,
        time_to: datetime | None,
    ) -> list[dict[str, object]]:
        if time_column is None or (time_from is None and time_to is None):
            return list(rows)
        # Half-open ``[from, to)`` in UTC, per tripl.core.bucketing: a row exactly
        # on ``time_to`` belongs to the NEXT window, so adjacent windows tile
        # without double-counting a boundary row. ``to_utc`` normalizes both the
        # bounds and the row so a naive datetime is read as UTC rather than in the
        # host's local zone.
        lower = to_utc(time_from) if time_from is not None else None
        upper = to_utc(time_to) if time_to is not None else None
        out: list[dict[str, object]] = []
        for row in rows:
            raw = row.get(time_column)
            if not isinstance(raw, datetime):
                continue
            moment = to_utc(raw)
            if lower is not None and moment < lower:
                continue
            if upper is not None and moment >= upper:
                continue
            out.append(row)
        return out

    def _bucket_groups(
        self,
        base_query: str,
        table: str,
        time_column: str,
        interval: str,
        regular_columns: list[str],
        time_from: datetime,
        time_to: datetime,
        layout: JsonLayout = _NO_JSON,
    ) -> dict[tuple[object, ...], list[dict[str, object]]]:
        windowed = self._window_scan(base_query, table, time_column, time_from, time_to)
        groups: dict[tuple[object, ...], list[dict[str, object]]] = {}
        for row in windowed:
            bucket = self._bucket_start(row[time_column], interval)
            key = (
                bucket,
                *tuple(row.get(column) for column in regular_columns),
                *layout.values(row),
            )
            groups.setdefault(key, []).append(row)
        return groups

    def _sorted_items(
        self, groups: dict[tuple[object, ...], list[dict[str, object]]]
    ) -> list[tuple[tuple[object, ...], list[dict[str, object]]]]:
        return sorted(
            groups.items(),
            key=lambda kv: (kv[0][0], tuple(_bval(v) for v in kv[0][1:])),
        )

    def _sorted_breakdown_items(
        self, groups: dict[tuple[object, ...], list[dict[str, object]]]
    ) -> list[tuple[tuple[object, ...], list[dict[str, object]]]]:
        # Order by bucket, breakdown_value, then remaining regular columns.
        return sorted(
            groups.items(),
            key=lambda kv: (kv[0][0], _bval(kv[0][1]), tuple(_bval(v) for v in kv[0][3:])),
        )

    def _ranked_top_values(
        self,
        base_query: str,
        table: str,
        time_column: str | None,
        windowed: list[dict[str, object]],
        breakdown: str,
        values_limit: int | None,
    ) -> set[str] | None:
        """``_top_values`` ranked over the caller's whole window when one is set.

        Inside ``top_n_ranking_window`` the ranking reads the rows of THAT window,
        once per (query, column, limit, window), so every chunk of one collection
        folds the same values into ``'Other'``.
        """
        window = self._top_n_ranking_window
        if window is None or values_limit is None:
            return self._top_values(windowed, breakdown, values_limit)
        rank_from, rank_to = window
        return self._ranked_once(
            ("top_values", base_query, time_column, breakdown, values_limit, rank_from, rank_to),
            lambda: self._top_values(
                self._iter_scan(base_query, table, time_column, rank_from, rank_to),
                breakdown,
                values_limit,
            ),
        )

    def _top_values(
        self, windowed: Iterable[dict[str, object]], breakdown: str, values_limit: int | None
    ) -> set[str] | None:
        """Top ``values_limit - 1`` breakdown values by row count, or ``None``.

        ``None`` (no limit) means every value is kept and folds to ``is_other=0``.
        The tie-break in ``(-count, value)`` below is the BaseAdapter top-N
        contract: the three SQL adapters rank on
        the same key pair — count descending, then the value ascending — in
        their top-values pre-query, so the demo warehouse and a real one keep
        the same values when counts tie. Python compares ``str`` by code point,
        which is what each engine's value sort resolves to.
        """
        if values_limit is None:
            return None
        top_count = max(values_limit - 1, 0)
        counts: dict[str, int] = {}
        for row in windowed:
            value = self._breakdown_text(row, breakdown)
            counts[value] = counts.get(value, 0) + 1
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        return {value for value, _ in ranked[:top_count]}

    def _validate_breakdown_column(self, table: str, name: str) -> str:
        """A breakdown of counts: a column here (no JSON column holds properties)."""
        return self._validate_table_column(table, name)

    def _breakdown_text(self, row: dict[str, object], breakdown: str) -> str:
        """One row's breakdown value as text, ``''`` for NULL."""
        return _bval(row.get(breakdown))

    def _fold(self, top: set[str] | None, value: str) -> tuple[str, int]:
        if top is None or value in top:
            return value, 0
        return "Other", 1

    def _aggregate(
        self, members: list[dict[str, object]], agg_fn: MetricAggregation, measure: str | None
    ) -> object:
        agg = coerce_aggregation(agg_fn)
        if agg is MetricAggregation.count:
            return len(members)
        if measure is None:
            msg = f"aggregation {agg.value!r} requires a measure column"
            raise ValueError(msg)
        raw = [member.get(measure) for member in members]
        if agg is MetricAggregation.count_distinct:
            return len({value for value in raw if value is not None})
        present = [float(value) for value in raw if value is not None]  # type: ignore[arg-type]
        if not present:
            # NULL for ``sum`` too, not ``0.0``: standard SQL ``sum`` over an input
            # holding no non-NULL value is NULL, a GAP in the stored series.
            return None
        if agg is MetricAggregation.sum:
            return float(sum(present))
        if agg is MetricAggregation.avg:
            return sum(present) / len(present)
        if agg is MetricAggregation.min:
            return min(present)
        return max(present)

    def _spec_value(
        self, table: str, spec: AggregateSpec, members: list[dict[str, object]]
    ) -> object:
        measure = (
            self._validate_table_column(table, spec.column) if spec.column is not None else None
        )
        if spec.filter_sql:
            matching = [
                row for row in members if self._row_matches_filter(table, row, spec.filter_sql)
            ]
            if not matching:
                # The row-presence gate every adapter owes (the conditional-aggregate
                # contract on BaseAdapter), spelled here as the question the SQL
                # engines have to ask with a second aggregate — ClickHouse
                # ``countIf(cond)``, PostgreSQL ``count(*) FILTER (WHERE cond)``,
                # BigQuery ``COUNTIF(cond)``: a bucket with rows but none matching
                # reads as absent (NULL). Below it, a matching set whose measure is
                # NULL throughout still aggregates — to 0 for a distinct count — and
                # that 0 is a data point rather than a gap.
                return None
            return self._aggregate(matching, spec.aggregation, measure)
        return self._aggregate(members, spec.aggregation, measure)

    # -- interval bucketing ------------------------------------------------

    def _bucket_start(self, value: object, interval_code: str) -> datetime:
        """Floor a row's timestamp to its bucket, per the shared contract."""
        if not isinstance(value, datetime):
            msg = f"Cannot bucket non-datetime value: {value!r}"
            raise ValueError(msg)
        return floor_to_bucket(value, interval_code)

    # -- sql-metric support ------------------------------------------------
    def _reject_unsupported_scan(self, base_query: str) -> None:
        if _NON_SCAN_RE.search(base_query):
            msg = (
                "The in-memory warehouse only supports plain table scans and the "
                "seeded sql-metric queries; this query is not supported"
            )
            raise WarehouseCapabilityError(msg)

    def _row_matches_filter(self, table: str, row: dict[str, object], filter_sql: str) -> bool:
        """Evaluate a simple WHERE fragment against one row of ``table``.

        Comparisons of a column against a quoted-string or numeric literal,
        combined with ``AND`` / ``OR`` and grouping parentheses. Any other
        parenthesis (a subquery, a function call) survives into an atom and is
        refused.
        """
        return self._eval_filter(table, row, filter_sql.strip())

    def _eval_filter(self, table: str, row: dict[str, object], expression: str) -> bool:
        expression = self._strip_wrapping_parens(expression.strip())
        or_parts = self._split_top_level(expression, "or")
        if len(or_parts) > 1:
            return any(self._eval_filter(table, row, part) for part in or_parts)
        and_parts = self._split_top_level(expression, "and")
        if len(and_parts) > 1:
            return all(self._eval_filter(table, row, part) for part in and_parts)
        return self._atom_matches(table, row, expression)

    def _strip_wrapping_parens(self, expression: str) -> str:
        """Strip balanced parentheses that enclose the WHOLE expression.

        Only a paren pair whose opening bracket at index 0 closes at the final
        index is removed (repeatedly). ``(a) AND (b)`` is left untouched because
        its first ``(`` closes mid-string, so only true grouping wrappers like
        ``((status = 'x'))`` collapse.
        """
        while len(expression) >= 2 and expression[0] == "(" and expression[-1] == ")":
            masked = _mask_string_literals(expression)
            depth = 0
            wraps_whole = True
            for index, char in enumerate(masked):
                if char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                    if depth == 0 and index != len(masked) - 1:
                        wraps_whole = False
                        break
            if not wraps_whole:
                break
            expression = expression[1:-1].strip()
        return expression

    def _split_top_level(self, expression: str, keyword: str) -> list[str]:
        """Split ``expression`` on a whole-word ``keyword`` at paren depth zero."""
        parts: list[str] = []
        masked = _mask_string_literals(expression)
        lowered = masked.lower()
        depth = 0
        start = 0
        index = 0
        length = len(masked)
        klen = len(keyword)
        while index < length:
            char = masked[index]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            elif (
                depth == 0
                and lowered.startswith(keyword, index)
                and _has_word_boundaries(masked, index, index + klen)
            ):
                parts.append(expression[start:index])
                index += klen
                start = index
                continue
            index += 1
        parts.append(expression[start:])
        return [part.strip() for part in parts if part.strip()]

    def _atom_matches(self, table: str, row: dict[str, object], atom: str) -> bool:
        atom = self._strip_wrapping_parens(atom.strip())
        left, operator, right = _split_comparison(atom)
        return self._compare(row, self._filter_column(table, left), operator, right)

    def _compare(self, row: dict[str, object], column: str, operator: str, literal: str) -> bool:
        """Compare one row's ``column`` against a literal.

        The literal's SHAPE is validated before the row's value is looked at, so
        whether a fragment is refused never depends on the row. A ``NULL`` value
        makes every comparison false, including ``!=``: SQL's three-valued logic.
        """
        value = row.get(column)
        if literal.startswith("'"):
            expected = _decode_string_literal(literal)
            if operator not in ("=", "!=", "<>"):
                msg = f"Unsupported string comparison: {operator!r}"
                raise WarehouseCapabilityError(msg)
            if value is None:
                return False
            actual = _bval(value)
            return actual == expected if operator == "=" else actual != expected
        try:
            number = float(literal)
        except ValueError as exc:
            msg = f"Unsupported filter literal: {literal!r}"
            raise WarehouseCapabilityError(msg) from exc
        if value is None:
            return False
        try:
            actual_number = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            # A numeric literal compared against a text column. Refusing names the
            # column; letting float() raise reached the user as "Scan failed due
            # to an internal error." with nothing in it to act on.
            msg = f"Cannot compare column {column!r} to the numeric literal {literal!r}"
            raise WarehouseCapabilityError(msg) from exc
        if operator == "=":
            return actual_number == number
        if operator in ("!=", "<>"):
            return actual_number != number
        if operator == ">":
            return actual_number > number
        if operator == ">=":
            return actual_number >= number
        if operator == "<":
            return actual_number < number
        return actual_number <= number
