from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import datetime
from typing import Any, override

import clickhouse_connect
from clickhouse_connect.datatypes.registry import get_from_name
from clickhouse_connect.driver import httputil
from clickhouse_connect.driver.exceptions import DatabaseError
from urllib3 import PoolManager
from urllib3.response import BaseHTTPResponse

from tripl.core.adapters.base import (
    ColumnInfo,
    FieldContractExpectation,
)
from tripl.core.adapters.dialect_sql_adapter import (
    DialectSqlAdapter,
    LiteralBinder,
    ValueBinder,
    double_out_of_range,
)
from tripl.core.adapters.sql_common import (
    IDENTIFIER_PART_RE,
    IDENTIFIER_RE,
    SCHEMA_ROW_LIMIT,
    json_path_parts,
    truncate_sql,
)
from tripl.core.bucketing import format_utc_literal
from tripl.core.intervals import IntervalUnit, get_interval
from tripl.core.warehouse_types import ComplexKind, TimeKind, classify_complex, classify_time
from tripl.json_paths import (
    decode_json_path_value,
    json_safe,
    set_nested_value,
    split_property_field,
)
from tripl.models.domain_enums import MetricAggregation

# System databases that hold ClickHouse internals, not user data. They are
# excluded from catalog introspection so autocomplete only surfaces queryable
# user tables. ClickHouse exposes both `information_schema` and its uppercase
# alias `INFORMATION_SCHEMA`; exclude both.
_SYSTEM_DATABASES = ("system", "information_schema", "INFORMATION_SCHEMA")

logger = logging.getLogger(__name__)


def _normalized_type_name(server_type: str) -> str:
    """A server type string as clickhouse-connect names it; unchanged if unparsable."""
    try:
        return str(get_from_name(server_type).name)
    except Exception:  # noqa: BLE001
        return server_type


# JSON path *discovery* (preview) enumeration functions. "dynamic" lists only the
# important typed subcolumn paths (fast); "all" lists every path incl. shared-data
# paths. Both are JSON-only: given a Map or a Tuple they raise
# `ILLEGAL_TYPE_OF_ARGUMENT`, so discovery is skipped for those families rather
# than run with a different function. The scan-time shape expression does branch
# per family — see `_json_paths_expression`.
_JSON_PATH_DISCOVERY_FUNCS = {"all": "JSONAllPaths", "dynamic": "JSONDynamicPaths"}
_DEFAULT_JSON_PATH_DISCOVERY = "dynamic"


class _NoRedirectPoolManager(PoolManager):
    """urllib3 pool manager that returns 3xx responses instead of following them.

    ``clickhouse-connect`` leaves redirects enabled by default, which would
    follow a ``Location`` header to an unvetted host. Returning 3xx lets the
    driver raise it as an HTTP error.
    """

    # urllib3 narrows this signature against its own base class the same way.
    @override
    def urlopen(  # type: ignore[override]
        self, method: str, url: str, redirect: bool = True, **kw: Any
    ) -> BaseHTTPResponse:
        return super().urlopen(method, url, redirect=False, **kw)


def _no_redirect_pool(server_host_name: str | None) -> _NoRedirectPoolManager:
    """The pool a vetted connection uses, with the TLS options the driver would set.

    The driver builds a pool with these options itself only when it is not
    handed one: the certificate is checked against ``server_host_name`` (the
    configured name) while the connection goes to the vetted address.
    """
    options: dict[str, Any] = {"verify": True}
    if server_host_name:
        options["assert_hostname"] = server_host_name
        options["server_hostname"] = server_host_name
    return _NoRedirectPoolManager(**httputil.get_pool_manager_options(**options))


def _release_pool(pool: PoolManager) -> None:
    # The driver records every pool manager it touches for its connection-age
    # reset; a pool it did not create is never removed from there by the driver.
    pool.clear()
    httputil.all_managers.pop(pool, None)


class ClickHouseAdapter(DialectSqlAdapter):
    """ClickHouse over the shared statements; what it spells its own way is below.

    ``if`` / ``multiIf`` for ``CASE``, ``LIMIT n BY`` for the ranking window, the ``-If``
    aggregates, ``GROUP BY ALL``, and one shape function per nested family.
    """

    engine_label = "ClickHouse"
    _COUNT_IF = "countIf"
    _GROUP_BY_ALL = True
    _NESTED_INLINE = True

    #: The client's own no-redirect pool, when it has one (``follow_redirects=False``).
    _pool: PoolManager | None = None

    def __init__(
        self,
        host: str,
        port: int,
        database: str,
        username: str = "",
        password: str = "",
        json_path_discovery: str | None = None,
        follow_redirects: bool = True,
        **kwargs: Any,
    ) -> None:
        # ``follow_redirects=False`` for a connection to a vetted address: the
        # client gets its own pool that never follows a redirect, released on
        # ``close``.
        if not follow_redirects:
            self._pool = _no_redirect_pool(kwargs.get("server_host_name"))
            kwargs = {**kwargs, "pool_mgr": self._pool}
        try:
            self._client = clickhouse_connect.get_client(
                host=host,
                port=port,
                database=database,
                username=username or "default",
                password=password or "",
                **kwargs,
            )
        except BaseException:
            if self._pool is not None:
                _release_pool(self._pool)
            raise
        self._allowed_columns: set[str] = set()
        # Which path-enumeration function the JSON path discovery query uses.
        # Unknown/None falls back to the default ("dynamic").
        self._json_path_discovery = (
            json_path_discovery
            if json_path_discovery in _JSON_PATH_DISCOVERY_FUNCS
            else _DEFAULT_JSON_PATH_DISCOVERY
        )

    def close(self) -> None:
        try:
            self._client.close()
        finally:
            if self._pool is not None:
                _release_pool(self._pool)

    def _run(
        self, sql: str, params: ValueBinder | None = None, *, timeout_cap: float | None = None
    ) -> tuple[list[str], list[tuple[object, ...]]]:
        """Execute one statement; the client's ``send_receive_timeout`` bounds the wait.

        ``params`` carries nothing to send: every value is already a literal in
        ``sql``. No statement here has a ``timeout_cap``.
        """
        del params, timeout_cap
        result = self._client.query(sql)
        return list(result.column_names), [tuple(row) for row in result.result_rows]

    def _new_params(self) -> LiteralBinder:
        return LiteralBinder(self._quote_string)

    def get_columns(self, base_query: str) -> list[ColumnInfo]:
        """Introspect columns with ``DESCRIBE TABLE`` so the query does not scan shards.

        Avoids Distributed-table shard reads that ``SELECT * ... LIMIT 0``
        triggers. Falls back to ``LIMIT 0`` on ``DatabaseError`` if a server
        refuses ``DESCRIBE``.
        """
        try:
            described = self._describe_columns(base_query)
        except DatabaseError:
            logger.warning(
                "ClickHouse: DESCRIBE of the base query failed; introspecting with LIMIT 0",
                exc_info=True,
            )
            described = self._limit_zero_columns(base_query)
        columns = [
            ColumnInfo(name=name, type_name=type_name, is_nullable="Nullable" in type_name)
            for name, type_name in described
        ]
        return self._remember_columns(base_query, columns)

    def _describe_columns(self, base_query: str) -> list[tuple[str, str]]:
        """Return ``(name, type)`` pairs from ``DESCRIBE TABLE``.

        Normalizes server type strings through ``clickhouse-connect`` so spacing
        and quoting match the ``LIMIT 0`` path's ``type_info.name``.
        """
        _, rows = self._run(f"DESCRIBE TABLE ({base_query})")
        return [(str(row[0]), _normalized_type_name(str(row[1]))) for row in rows]

    def _limit_zero_columns(self, base_query: str) -> list[tuple[str, str]]:
        result = self._client.query(f"SELECT * FROM ({base_query}) AS _src LIMIT 0")
        # clickhouse-connect type objects render their object repr under str()
        # (e.g. "<...Float32 object at 0x...>"); their `.name` is the real
        # ClickHouse type ("Float32", "Nullable(Float32)"). Use it so type-based
        # logic (numeric measure detection, JSON inference) works.
        return [
            (name, getattr(type_info, "name", None) or str(type_info))
            for name, type_info in zip(result.column_names, result.column_types, strict=False)
        ]

    def _schema_rows(self) -> list[tuple[object, ...]]:
        # Introspect every non-system database, not just the connection's current
        # one: on real ClickHouse the user's tables often live in a different
        # database than the connection default, or they reference `db.table`
        # across databases. `database = currentDatabase()` is computed server-side
        # so the "bare vs qualified" decision is correct even when the connection
        # has no/`default` database set (the server resolves currentDatabase()).
        excluded = ", ".join(f"'{name}'" for name in _SYSTEM_DATABASES)
        sql = (
            "SELECT database, table, name, type, "
            "database = currentDatabase() AS is_current_database "
            "FROM system.columns "
            f"WHERE database NOT IN ({excluded}) "
            f"ORDER BY database, table, position LIMIT {SCHEMA_ROW_LIMIT}"
        )
        logger.debug("CH schema introspection query: %s", truncate_sql(sql))
        # No per-query settings: tripl connects with read-only ClickHouse users,
        # which reject setting overrides ("Setting ... is unknown or readonly").
        # The row LIMIT and the connection-level timeout bound the query instead.
        _, rows = self._run(sql)
        return rows

    @override
    def json_string_source(self, base_query: str, columns: list[str]) -> str:
        """Parse String columns as ``JSON`` via ``SELECT * REPLACE``.

        Casts only text that ``isValidJSON`` and ``JSONType`` confirm is an object,
        because casting anything else raises and fails the statement. Invalid JSON,
        scalars, arrays and NULL read as ``{}``: the cast target is plain ``JSON``,
        not ``Nullable(JSON)``.
        """
        replacements: list[str] = []
        for column in columns:
            if not IDENTIFIER_PART_RE.match(column):
                msg = f"Invalid column name: {column}"
                raise ValueError(msg)
            quoted = self._quote_ident(column)
            replacements.append(f"{self._json_object_or_null(quoted)} AS {quoted}")
        if not replacements:
            return base_query
        return f"SELECT * REPLACE ({', '.join(replacements)}) FROM ({base_query}) AS _json_src"

    def _json_object_or_null(self, quoted: str) -> str:
        """``{}`` where the text is no JSON object: this ``JSON`` type holds no NULL."""
        text = f"ifNull(toString({quoted}), '')"
        return (
            f"CAST(if(isValidJSON({text}) AND JSONType({text}) = 'Object', {text}, '{{}}'), 'JSON')"
        )

    json_path_samples_are_text = True

    @override
    def get_json_path_samples(
        self,
        base_query: str,
        json_columns: list[str],
        *,
        time_column: str | None = None,
        time_from: datetime | None = None,
        time_to: datetime | None = None,
        path_limit: int = 1000,
        sample_limit: int = 3,
        sample_row_limit: int = 1000,
        include_objects: bool = False,
    ) -> dict[str, dict[str, list[object]]]:
        """Discover JSON leaf paths and sample values over a bounded row sample.

        Uses ``JSONDynamicPaths`` or ``JSONAllPaths`` per ``json_path_discovery``.
        Returns ``{}`` for ``Map`` and ``Tuple`` columns because both functions
        reject them and ``_json_subcolumn`` cannot address Map keys.
        """
        if not json_columns or path_limit <= 0 or sample_limit <= 0 or sample_row_limit <= 0:
            return {column: {} for column in json_columns}

        samples_by_column: dict[str, dict[str, list[object]]] = {}
        where_clause = self._time_window_where_clause(time_column, time_from, time_to)
        # Bound discovery to a sample of source rows. The path enumeration below
        # otherwise scans the whole source (no LIMIT survives a GROUP BY), which
        # turns into a full-table scan and trips the timeout on large tables.
        sampled_source = (
            f"(SELECT * FROM ({base_query}) AS _src{where_clause} LIMIT {int(sample_row_limit)})"
        )
        path_fn = _JSON_PATH_DISCOVERY_FUNCS[self._json_path_discovery]
        for column in json_columns:
            c = self._validate_column(column)
            if self._nested_kind(c) is not ComplexKind.json:
                samples_by_column[c] = {}
                continue
            path_sql = (
                "SELECT _path "
                "FROM ("
                f"SELECT arrayJoin({path_fn}(`{c}`)) AS _path "
                f"FROM {sampled_source} AS _sample"
                ") "
                "WHERE _path != '' "
                "GROUP BY _path "
                "ORDER BY _path "
                f"LIMIT {int(path_limit)}"
            )
            logger.debug("CH JSON path discovery query: %s", truncate_sql(path_sql))
            _, path_rows = self._run(path_sql)

            paths: list[str] = []
            for row in path_rows:
                path = str(row[0])
                try:
                    self._json_path_expression(c, path)
                except ValueError:
                    logger.info("Skipping unsupported JSON path %s.%s", c, path)
                    continue
                paths.append(path)

            column_samples: dict[str, list[object]] = {path: [] for path in paths}
            samples_by_column[c] = column_samples
            if not paths:
                continue

            select_parts: list[str] = []
            path_by_alias: dict[str, str] = {}
            for index, path in enumerate(paths):
                alias = f"__json_path_{index}"
                select_parts.append(f"{self._json_path_expression(c, path)} AS `{alias}`")
                path_by_alias[alias] = path

            sample_sql = f"SELECT {', '.join(select_parts)} FROM {sampled_source} AS _sample"
            logger.debug("CH JSON path sample query: %s", truncate_sql(sample_sql))
            sample_names, sample_rows = self._run(sample_sql)
            index_to_path = {
                index: path_by_alias[name]
                for index, name in enumerate(sample_names)
                if name in path_by_alias
            }
            # Object paths are every proper prefix of a leaf. They are not read
            # with a query of their own: each sample row already holds all of
            # its leaves, so one row's object is rebuilt from them here.
            object_paths = (
                sorted(
                    {
                        ".".join(path.split(".")[:take])
                        for path in paths
                        for take in range(1, path.count(".") + 1)
                    }
                    - set(paths)
                )
                if include_objects
                else []
            )
            for path in object_paths:
                column_samples[path] = []
            seen_by_path: dict[str, set[str]] = {path: set() for path in column_samples}

            for row in sample_rows:
                if all(len(values) >= sample_limit for values in column_samples.values()):
                    break
                for index, path in index_to_path.items():
                    if len(column_samples[path]) >= sample_limit:
                        continue
                    value = row[index]
                    if value is None or value == "null":
                        continue
                    sample_key = str(value)
                    if sample_key in seen_by_path[path]:
                        continue
                    seen_by_path[path].add(sample_key)
                    column_samples[path].append(value)
                if object_paths:
                    self._sample_row_objects(
                        row, index_to_path, object_paths, column_samples, seen_by_path, sample_limit
                    )

        return samples_by_column

    @staticmethod
    def _sample_row_objects(
        row: Sequence[object],
        index_to_path: dict[int, str],
        object_paths: list[str],
        column_samples: dict[str, list[object]],
        seen_by_path: dict[str, set[str]],
        sample_limit: int,
    ) -> None:
        """Add one sample row's nested objects, as JSON text, to the samples.

        A leaf the row does not carry reads back as ``null``, the same as one
        it carries as null, so neither is a key of the rebuilt object; an
        object with no key left is no sample.
        """
        leaves: dict[str, object] = {}
        for index, path in index_to_path.items():
            value = decode_json_path_value(row[index])
            if value is not None:
                leaves[path] = value
        for object_path in object_paths:
            if len(column_samples[object_path]) >= sample_limit:
                continue
            prefix = object_path + "."
            rebuilt: dict[str, object] = {}
            for path, value in leaves.items():
                if path.startswith(prefix):
                    set_nested_value(rebuilt, path.removeprefix(prefix), value)
            if not rebuilt:
                continue
            # ``toJSONString``'s own spelling, so the text is the one the
            # leaves come back in.
            text = json.dumps(
                json_safe(rebuilt), ensure_ascii=False, sort_keys=True, separators=(",", ":")
            )
            if text in seen_by_path[object_path]:
                continue
            seen_by_path[object_path].add(text)
            column_samples[object_path].append(text)

    def _quote_ident(self, name: str) -> str:
        """``name`` in backticks; refuses a name outside the identifier grammar.

        Refused rather than escaped: a spec key is the one name here that no
        other check has seen.
        """
        if not IDENTIFIER_RE.match(name):
            msg = f"Invalid identifier: {name!r}"
            raise ValueError(msg)
        return f"`{name}`"

    def _bucket_expression(self, time_column: str, interval_code: str) -> str:
        """Translate an interval code into ClickHouse UTC bucket SQL.

        Must match ``tripl.core.bucketing.floor_to_bucket``. Explicit ``'UTC'``
        prevents column-timezone bucketing, and weeks use
        ``toDateTime(toMonday(...))`` so 1w returns ``DateTime`` instead of ``Date``.
        """
        spec = get_interval(interval_code)
        col = f"`{self._validate_column(time_column)}`"
        if spec.unit is IntervalUnit.week:
            return f"toDateTime(toMonday({col}, 'UTC'), 'UTC')"
        return f"toStartOfInterval({col}, INTERVAL {spec.count} {spec.unit.value.upper()}, 'UTC')"

    def _nested_kind(self, column: str) -> ComplexKind:
        """Return the nested family (JSON, Map, or Tuple) for ``column``.

        ``is_complex_type`` classifies all three as nested, so dialect dispatch
        lives here. Defaults to JSON when column types were not introspected.
        """
        type_name = self._column_types.get(column)
        if type_name is None:
            return ComplexKind.json
        kind = classify_complex(type_name)
        if kind is None:
            msg = (
                f"ClickHouse: column {column!r} has scalar type {type_name} and holds "
                "no nested paths."
            )
            raise ValueError(msg)
        return kind

    def _json_paths_expression(self, column: str) -> str:
        """Return a sorted ``Array(String)`` of one row's nested keys or paths.

        ``JSONAllPaths`` fails on Map and Tuple, so Map uses ``mapKeys`` and Tuple
        uses ``tupleNames``. Map keys are cast to String inside ``arraySort``: the
        result stays ``Array(String)`` for any key type, and the order matches the
        string sort the Python readers apply.
        """
        c = self._validate_column(column)
        kind = self._nested_kind(c)
        if kind is ComplexKind.map:
            return f"arraySort(arrayMap(k -> toString(k), mapKeys(`{c}`)))"
        if kind is ComplexKind.struct:
            return f"arraySort(tupleNames(`{c}`))"
        return f"arraySort(JSONAllPaths(`{c}`))"

    def _json_path_expression(self, column: str, path: str) -> str:
        return f"toJSONString({self._json_subcolumn(column, path)})"

    def _json_subcolumn(self, column: str, path: str) -> str:
        """The value at ``path`` in the type ClickHouse keeps it in."""
        parts = "".join(f".`{part}`" for part in json_path_parts(path))
        return f"`{self._validate_column(column)}`{parts}"

    def _string_value_expression(self, column: str) -> str:
        return f"ifNull(toString(`{self._validate_column(column)}`), '')"

    def _property_value_expression(self, column: str, path: str) -> str:
        """Extract a nested property path as ``Nullable(String)``.

        Returns NULL when the path is absent. Uses ``_json_subcolumn`` for JSON
        and Tuple columns; Map columns only support single-segment keys.
        """
        c = self._validate_column(column)
        if self._nested_kind(c) is ComplexKind.map:
            if "." in path:
                msg = f"ClickHouse: Map column {c!r} has no nested path {path!r}"
                raise ValueError(msg)
            key = self._quote_string(path)
            return f"if(mapContains(`{c}`, {key}), toString(`{c}`[{key}]), NULL)"
        expr = self._json_subcolumn(c, path)
        return f"if(isNull({expr}), NULL, toString({expr}))"

    def _field_value_expression(self, field: str) -> str:
        """``_string_value_expression`` for a scalar column or a property entry."""
        if split_property_field(field) is None:
            return self._string_value_expression(field)
        return f"ifNull({self._field_operand(field)}, '')"

    def _quote_string(self, value: str) -> str:
        escaped = value.replace("\\", "\\\\").replace("'", "\\'")
        return f"'{escaped}'"

    @override
    def _time_kind(self, time_column: str) -> TimeKind:
        return classify_time(self._column_types.get(time_column, ""))

    def _time_literal(self, time_column: str, value: datetime) -> str:
        """Render a datetime as a ``DateTime64(6, 'UTC')`` ClickHouse literal.

        Uses ``parseDateTime64BestEffort`` with an explicit ``+00:00`` offset
        and pinned ``'UTC'`` result zone so non-UTC columns cannot reinterpret
        the bound in their own timezone and microseconds are preserved.
        """
        del time_column
        return f"parseDateTime64BestEffort('{format_utc_literal(value)}', 6, 'UTC')"

    @override
    def _probe_contract_regex(self, pattern: str) -> None:
        """Compile ``pattern`` in ClickHouse RE2 with a table-less query.

        Uses ``_quote_string`` (matching the contract SQL escaping) so the probe
        compiles the exact pattern that the contract statement will send.
        """
        self._run(f"SELECT match('', {self._quote_string(pattern)})")

    @override
    def _case(self, branches: list[tuple[str, str]], otherwise: str) -> str:
        pairs = ", ".join(f"{condition}, {value}" for condition, value in branches)
        return f"{'if' if len(branches) == 1 else 'multiIf'}({pairs}, {otherwise})"

    def _cast_text(self, expr: str) -> str:
        return f"toString({expr})"

    @override
    def _nested_select_group(
        self, names: list[str], sql_by_name: dict[str, str]
    ) -> tuple[list[str], list[str]]:
        # No aliases: one spelled like its column would stand for that column in
        # the statement's other expressions.
        columns = [sql_by_name[name] for name in names]
        return columns, columns

    @override
    def _top_values_per_column(self, counted: str, limit: int) -> str:
        # The value is the tie-break the BaseAdapter top-N contract requires.
        # ClickHouse compares String byte by byte, so it needs no collation.
        return (
            f"SELECT _breakdown_column, _breakdown_value FROM ({counted}) "
            "ORDER BY _breakdown_column, _cnt DESC, _breakdown_value "
            f"LIMIT {limit} BY _breakdown_column"
        )

    @override
    def _aggregate_where(
        self, aggregation: MetricAggregation, measure_sql: str, condition: str
    ) -> str:
        """The ``-If`` variant, gated on a matching row where it would not be NULL.

        Over no matching rows ``sumIf`` answers 0 and ``minIf`` / ``maxIf`` /
        ``avgIf`` a type extreme or NaN, which would pass for a data point (see
        the conditional aggregates section of ``BaseAdapter``).
        """
        if aggregation is MetricAggregation.count_distinct:
            return f"uniqExactIf({measure_sql}, {condition})"
        aggregate = f"{aggregation.value}If({measure_sql}, {condition})"
        return f"if({self._count_where(condition)} = 0, NULL, {aggregate})"

    def _contract_text(self, field: str) -> str:
        return f"ifNull(toString({self._field_operand(field)}), '')"

    def _regex_mismatch(self, value: str, pattern: str) -> str:
        return f"NOT match({value}, {pattern})"

    def _out_of_range(self, value: str, expectation: FieldContractExpectation) -> str:
        return double_out_of_range(f"toFloat64OrNull({value})", expectation)

    @override
    def _contract_sample(self, value: str | None, bad: str) -> str:
        return f"anyIf({value or "'<NULL>'"}, {bad})"
