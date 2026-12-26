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
    """A urllib3 pool manager that returns a 3xx instead of following it.

    clickhouse-connect sends every request through ``PoolManager.request``
    without a ``redirect`` argument, and urllib3's ``PoolManager.urlopen``
    follows a redirect by default, to whatever host the ``Location`` header
    names, resolved afresh. A vetted public "ClickHouse" answering
    ``307 Location: http://<internal host>/`` would then be followed to an
    address nobody vetted. Returned instead, the 3xx is an error the driver
    raises like any other non-2xx answer.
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
        """The base query's columns, from ``DESCRIBE`` — the query itself never runs.

        ``SELECT * ... LIMIT 0`` used to answer this, and on a Distributed table
        that is not free: every shard still starts reading. Measured on a
        production cluster: 290k rows and 500 MiB per call, 6-11 s on average and
        up to 46 s, against 7 ms for ``DESCRIBE`` on the same query. Every scan
        and every scheduled tick introspects first, so that was pure latency.

        ``DESCRIBE`` needs the same grants (it analyzes the subquery, which checks
        SELECT on what it reads) and is allowed under ``readonly=1``. A server
        that refuses it anyway falls back to the old query, once per call.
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
        """``(name, type)`` per column of ``base_query``, via ``DESCRIBE TABLE``.

        The type string goes through clickhouse-connect's own parser so it reads
        exactly as the ``LIMIT 0`` path's ``type_info.name`` did: the server
        prints ``JSON(max_dynamic_paths=128)`` and ``Tuple(a String)``, the
        library ``JSON(max_dynamic_paths = 128)`` and ``Tuple(`a` String)``, and
        type-directed code downstream must not see the difference.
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
        """Parse String columns as ``JSON`` in a wrapper over ``base_query``.

        ``SELECT * REPLACE`` keeps every other column, and its position, as it
        was. The text is cast only when ``isValidJSON`` and ``JSONType`` agree
        it is a JSON object: a cast of anything else (malformed text, a bare
        scalar, an array, NULL) raises, so such a row reads as ``{}`` instead —
        no paths, which the scan counts as a row missing every key. The cast is
        one parse per row read; every statement already bounds the rows it
        reads (sample LIMITs, the scan window), so the cost scales with those
        and not with the table.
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
        """Discover JSON paths independently from visible preview rows.

        The enumeration function is chosen by the connection's json_path_discovery
        mode: "dynamic" (JSONDynamicPaths, default) surfaces only the important
        typed subcolumn paths and is much faster on wide JSON columns; "all"
        (JSONAllPaths) lists every path including shared-data ones. It runs across
        the source query so the UI sees path candidates even when they do not
        appear in the small preview sample. The scan's own shape column is built by
        ``_json_paths_expression``, which picks its function from the column's nested
        family and is unaffected by this setting.

        Only ``JSON`` columns are enumerated. ``json_columns`` is filled by a split
        that also counts ``Map`` and ``Tuple`` as nested, and for those this returns
        an empty mapping — no query, no error. Both discovery functions reject them
        outright, and even with an enumerator the sample query below could not read a
        Map leaf: ``_json_subcolumn`` compiles a path to ``tupleElement``-style
        member access, which ClickHouse refuses on a Map. A Map/Tuple column still
        reaches the scan with its shape intact via ``_json_paths_expression``; what it
        has no route to is a *selectable value path*, so offering the user none is the
        honest answer rather than a half-open capability.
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
        """Translate an interval code into ClickHouse bucket SQL.

        Must agree with ``tripl.core.bucketing.floor_to_bucket``.

        The explicit ``'UTC'`` argument is load-bearing: without it
        ``toStartOfInterval`` buckets in the *column's* timezone, so a DateTime
        column declared in, say, ``Asia/Tokyo`` lands rows in the wrong day
        (verified on ClickHouse 26.6 — a Tokyo 05:30 row buckets to the Tokyo day,
        not the UTC one).

        The week form needs a word, because the obvious reading is wrong.
        ClickHouse's ``toStartOfInterval(col, INTERVAL 1 WEEK)`` does *not* bin off
        the epoch Thursday — it is already Monday-aligned and anchored at
        1970-01-05, i.e. it agrees with :data:`~tripl.core.bucketing.WEEK_ORIGIN`.
        ``toMonday`` is used anyway for a different reason: ``toStartOfInterval``
        with a WEEK interval returns a **Date**, not a DateTime, so a 1w bucket
        would come back from clickhouse-connect as ``datetime.date`` while every
        other interval yields ``datetime.datetime``. ``toDateTime(toMonday(...))``
        keeps the bucket column a DateTime across all five intervals.
        """
        spec = get_interval(interval_code)
        col = f"`{self._validate_column(time_column)}`"
        if spec.unit is IntervalUnit.week:
            return f"toDateTime(toMonday({col}, 'UTC'), 'UTC')"
        return f"toStartOfInterval({col}, INTERVAL {spec.count} {spec.unit.value.upper()}, 'UTC')"

    def _nested_kind(self, column: str) -> ComplexKind:
        """Which nested family a column belongs to: JSON document, Map or Tuple.

        The regular/nested split that fills ``json_columns`` is
        :func:`~tripl.core.warehouse_types.is_complex_type`, which puts all three
        families in the nested bucket — and that predicate is recomputed independently
        in eight modules across ``core`` and ``worker``, so narrowing it at the split
        is not an option. Narrowing it in the shared classifier is worse still:
        BigQuery relies on ``struct`` staying nested to expand its declared RECORD
        paths. The dialect knowledge has to live behind the adapter instead, which is
        also where BigQuery put it (``BigQueryAdapter._complex_kind``).

        Falls back to JSON when the column's type was never introspected. Every
        statement that groups reads the types first (``_ensure_column_types``);
        only path discovery can be asked without them.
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
        """Sorted ``Array(String)`` describing ONE row's nested-value shape.

        Named after :meth:`PostgresAdapter._json_paths_expression` on purpose: it
        plays the same role — the single place a dialect renders "what shape does this
        row's nested value have" for the scan's ``GROUP BY`` — and the analyzer
        (``core/analyzers/cardinality.py``) counts each distinct array as one document
        shape.

        ``JSONAllPaths`` is not polymorphic over ClickHouse's three nested families.
        Verified on ClickHouse 26.5.4.14: ``arraySort(JSONAllPaths(map('a','b')))``
        and the same call on a ``Tuple`` both fail with ``Code: 43 ... requires
        argument with type JSON ... (ILLEGAL_TYPE_OF_ARGUMENT)``. Emitting it
        unconditionally is what made a single Map or Tuple column anywhere in the
        source query kill every scan and every metrics collection for that config.

        So, per family:

        - ``JSON``  -> ``JSONAllPaths``: full nested leaf paths, a columnar metadata
          read, and what this adapter has always emitted.
        - ``Map``   -> the row's key set. ``mapKeys`` alone leaks the key type into
          the result (verified: ``arraySort(mapKeys(map(2,'b',10,'a')))`` is
          ``Array(UInt8)``), so the cast to String happens INSIDE ``arraySort`` and
          the sort is therefore lexicographic: ``['10','2']``, not ``[2,10]``. That
          is deliberate — every Python consumer of this cell (``cardinality.py``,
          ``event_plan.py``, ``metric_rows.py``) re-imposes ``sorted(str(p) ...)``,
          so sorting the raw keys first would produce a SQL-side order the analyzer
          immediately contradicts. No engine error was observed with a non-String
          element type; the cast is here so all three branches answer
          ``Array(String)`` and the shape column's SQL type does not depend on which
          nested family the user's column happens to be. Those columns sit side by
          side as grouping keys in the GROUPING SETS statement built by
          ``get_time_bucketed_breakdown_counts_multi``.
        - ``Tuple`` -> ``tupleNames``, the declared field names (already
          ``Array(String)``). A Tuple's shape cannot vary row to row, so this column
          groups to a single constant — degenerate, but correct, and it keeps the
          returned ``json_col_names`` list byte-identical to what the caller passed,
          which the row-indexing contract in ``cardinality.py`` depends on.

        Alternatives rejected: dropping the column silently deletes a user's field
        from the event plan with no message, and demoting it to ``toString(col)``
        would move the name into the regular bucket while the seven modules other than
        ``cardinality.py`` that recompute the same predicate still classify it as
        nested and hunt for path combinations that no longer exist.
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
        """One property (a JSON path of a nested column) as a Nullable(String).

        NULL when the row does not carry the path, so a property behaves like a
        nullable scalar column in breakdowns and contracts (F23, #306). Built on
        ``_json_subcolumn`` — the same validated, backticked subcolumn
        access the scan's ``json_value_paths`` use — for JSON and named Tuple
        columns; a Map has keys rather than paths, so only a one-segment path
        addresses it, and the key goes through ``_quote_string``.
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
        """Render a datetime as an unambiguously-UTC ClickHouse timestamp.

        The old form here was ``value.strftime("%Y-%m-%d %H:%M:%S")``, which is
        wrong twice over: ``strftime`` silently drops ``tzinfo`` (an aware
        non-UTC datetime yields its *local* wall clock, not the UTC instant), and
        the resulting offset-less literal is read by ClickHouse in the **column's**
        timezone. Verified on ClickHouse 26.6: against a ``DateTime('Asia/Tokyo')``
        column, ``col >= '2026-07-12 05:30:00'`` compares the literal as Tokyo
        wall-clock and answers *true*, where the same instant expressed in UTC
        answers *false*. That is a whole-window shift on any non-UTC column.

        :func:`~tripl.core.bucketing.format_utc_literal` emits the instant with an
        explicit ``+00:00``. ``parseDateTime64BestEffort`` is the function that
        honors that offset (verified: ``...+03:00`` parses to 02:30Z, not 05:30Z)
        and it returns ``DateTime64(6, 'UTC')`` — scale 6 so the microseconds the
        contract preserves survive into the bound, and a pinned result timezone so
        the comparison cannot be reinterpreted in the column's or server's zone.
        """
        del time_column
        return f"parseDateTime64BestEffort('{format_utc_literal(value)}', 6, 'UTC')"

    @override
    def _probe_contract_regex(self, pattern: str) -> None:
        """Have ClickHouse compile the pattern with RE2, over no rows at all.

        ``match()`` against a constant empty haystack still has to build the
        regex, so a pattern RE2 rejects raises here — the same exception it would
        otherwise raise from inside the contract statement, except that here it
        costs one expectation instead of every contract in the scan. The
        statement reads no table, so it is not a scan of anything.

        The pattern goes through ``_quote_string`` exactly as the contract
        statement does it, and that is load-bearing rather than tidy: this
        adapter escapes a backslash on the way in, so quoting the probe any other
        way would compile a DIFFERENT pattern from the one it authorizes.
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
