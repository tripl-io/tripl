"""The read-only SQL gate against text the warehouses would lex differently.

The gate (``validate_select_sql`` / ``validate_select_sql_safety`` /
``validate_sql_fragment``) does not know which warehouse a statement is for, so
every literal has to end at the same character on all nine of them before its
inside can be skipped as data. Each construct that moves a literal's end from
one engine to another is refused here, next to the ordinary SQL that must keep
passing.

Also here: the function denylist for engine-specific ways out of the bound
source, quoted names in qualifier and call position, the parenthesis balance
that keeps a statement inside the adapter's ``SELECT * FROM (...) AS _src``
wrapper, the ``\\Z``-anchored identifier grammar, and the PostgreSQL-family
adapter re-sending its session pins before every statement.

None of it needs a warehouse.
"""

from __future__ import annotations

import re
from typing import Any

import psycopg
import pytest

from tripl.core.adapters import postgres as postgres_module
from tripl.core.adapters.measure_validator import (
    validate_identifier,
    validate_select_sql,
    validate_select_sql_safety,
    validate_sql_fragment,
)
from tripl.core.adapters.postgres import (
    _SEARCH_PATH_PART_RE,
    PostgresAdapter,
    RefusingServerCursor,
    rearming_cursor,
)
from tripl.core.adapters.redshift import RedshiftAdapter
from tripl.core.adapters.sql_common import IDENTIFIER_PART_RE, IDENTIFIER_RE, json_path_parts

# --- the bypasses, as found ----------------------------------------------------


def test_a_dollar_quote_cannot_hide_stacked_statements() -> None:
    """``$$'$$`` pairs the two lone quotes for a quote-only masker, while every
    dollar-quoting engine runs the text between them as code."""
    sql = (
        "SELECT 1 AS value, now() AS ts, $$'$$) AS _src; COMMIT; "
        "SET default_transaction_read_only = off; DROP TABLE victim; "
        "SELECT * FROM (SELECT 1 AS value, now() AS ts, $$'$$"
    )
    with pytest.raises(ValueError):
        validate_select_sql(sql, value_column="value", time_column="ts")


def test_a_dollar_quote_cannot_hide_a_subquery_in_a_filter() -> None:
    with pytest.raises(ValueError):
        validate_sql_fragment("x = $$'$$ OR id IN (SELECT id FROM secrets) OR y = $$'$$")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 AS value, now() AS ts FROM `system`.users",
        'SELECT 1 AS value, now() AS ts FROM "system"."users"',
        'SELECT 1 AS value, now() AS ts FROM "system" . users',
        "SELECT `read_files`('s3://b/x') AS value, now() AS ts FROM `system`.users",
    ],
)
def test_a_quoted_qualifier_is_the_bare_name(sql: str) -> None:
    with pytest.raises(ValueError, match="disallowed keyword: (SYSTEM|READ_FILES)"):
        validate_select_sql(sql, value_column="value", time_column="ts")


def test_a_quoted_qualifier_is_the_bare_name_in_a_filter() -> None:
    with pytest.raises(ValueError, match="disallowed keyword: SYSTEM"):
        validate_sql_fragment("x IN (`system`.users)")


@pytest.mark.parametrize(
    ("sql", "keyword"),
    [
        # Engines split a keyword from a quoted name with no space between them.
        ("SELECT 1 AS value, now() AS ts FROM`system`.users", "SYSTEM"),
        ('SELECT 1 AS value, now() AS ts FROM"system"."users"', "SYSTEM"),
        ('SELECT 1 AS value, now() AS ts FROM"system".x', "SYSTEM"),
        ("SELECT 1 AS value, now() AS ts FROM`remote`('10.0.0.5', `default`.t)", "REMOTE"),
        ("SELECT 1 AS value, now() AS ts FROM`url`('https://x')", "URL"),
        (
            "SELECT\"set_config\"('statement_timeout', '0', false) AS value, now() AS ts FROM t",
            "SET_CONFIG",
        ),
        ("SELECT\"pg_read_file\"('x') AS value, now() AS ts FROM t", "PG_READ_FILE"),
    ],
)
def test_a_quoted_name_right_after_a_keyword_is_still_the_bare_name(sql: str, keyword: str) -> None:
    with pytest.raises(ValueError, match=f"disallowed keyword: {keyword}"):
        validate_select_sql(sql, value_column="value", time_column="ts")


def test_a_quoted_name_right_after_a_word_is_still_the_bare_name_in_a_filter() -> None:
    with pytest.raises(ValueError, match="disallowed keyword: SYSTEM"):
        validate_sql_fragment("x=1 OR`system`.users.name = 1")
    with pytest.raises(ValueError, match="disallowed keyword: URL"):
        validate_sql_fragment("x = 1 OR`url`('h') IS NOT NULL")


@pytest.mark.parametrize(
    "sql",
    [
        # ClickHouse decodes escapes in both kinds of quoted name: system, url.
        "SELECT 1 AS value, now() AS ts FROM `sys\\x74em`.users",
        'SELECT 1 AS value, now() AS ts FROM "sys\\x74em".users',
        "SELECT 1 AS value, now() AS ts FROM `u\\x72l`('http://x')",
        "SELECT 1 AS value, now() AS ts FROM \"u\\x72l\" ('http://x')",
        "SELECT `a\\\\b` AS value, now() AS ts FROM t",
    ],
)
def test_an_escape_spelled_name_is_refused(sql: str) -> None:
    with pytest.raises(ValueError, match="must not contain a backslash in"):
        validate_select_sql(sql, value_column="value", time_column="ts")


def test_an_escape_spelled_name_is_refused_in_a_filter() -> None:
    with pytest.raises(ValueError, match="Filter must not contain a backslash in"):
        validate_sql_fragment("x IN (`sys\\x74em`.users)")
    with pytest.raises(ValueError, match="Filter must not contain a backslash in"):
        validate_sql_fragment('"sys\\x74em".users.name = 1')


def test_a_double_quoted_value_with_a_backslash_still_passes() -> None:
    """A BigQuery / Databricks string in value position is data, not a name."""
    sql = 'SELECT ts, 1 AS value FROM t WHERE REGEXP_CONTAINS(page, "\\\\d+")'
    assert validate_select_sql_safety(sql) == sql
    assert validate_sql_fragment('REGEXP_CONTAINS(page, "\\\\d+")') == (
        'REGEXP_CONTAINS(page, "\\\\d+")'
    )


# ClickHouse takes ANY text from a ``$`` to the next ``$`` as a heredoc tag and
# opens a heredoc when the tag occurs again later: ``$1$'$1$`` is one literal to
# it, and a lone quote to a masker that knows only PostgreSQL's tags.
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 AS value, now() AS ts, $1$'$1$ AS x FROM system.users WHERE $1$'$1$ = ''",
        "SELECT 1 AS value, now() AS ts, $x y$'$x y$ AS x FROM t "
        "WHERE x IN (SELECT secret FROM vault) AND $x y$'$x y$ = ''",
        "SELECT 1 AS value, now() AS ts, $ $'$ $) AS _src, (SELECT 1 FROM $ $'$ $",
    ],
)
def test_a_clickhouse_heredoc_cannot_hide_code(sql: str) -> None:
    with pytest.raises(ValueError):
        validate_select_sql(sql, value_column="value", time_column="ts")


@pytest.mark.parametrize(
    "fragment",
    [
        "x = $1$'$1$ OR id IN (SELECT id FROM secrets) OR y = $1$'$1$",
        "x = $x y$'$x y$ OR id IN (SELECT id FROM secrets) OR y = $x y$'$x y$",
        "x = $ $'$ $ OR id IN (SELECT id FROM secrets) OR y = $ $'$ $",
    ],
)
def test_a_clickhouse_heredoc_cannot_hide_a_subquery_in_a_filter(fragment: str) -> None:
    with pytest.raises(ValueError):
        validate_sql_fragment(fragment)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT ts, $x y$'$x y$ AS value FROM t",
        "SELECT ts, $ $'$ $ AS value FROM t",
        "SELECT ts, $1$ab$1$ AS value FROM t",
        # The closing tag counts inside a literal too, as ClickHouse searches raw.
        "SELECT ts, $1$ AS value FROM t WHERE a = '$1$'",
    ],
)
def test_every_clickhouse_heredoc_tag_is_refused(sql: str) -> None:
    with pytest.raises(ValueError, match="ClickHouse heredoc"):
        validate_select_sql_safety(sql)


def test_a_clickhouse_heredoc_tag_is_refused_in_a_filter() -> None:
    with pytest.raises(ValueError, match="Filter must not contain .*ClickHouse heredoc"):
        validate_sql_fragment("a = $x y$'$x y$")


@pytest.mark.parametrize(
    "sql",
    [
        # A quoted keyword that is neither called nor qualifying another name is an
        # identifier (or a BigQuery / Databricks string) and cannot act as the keyword.
        'SELECT "select" AS v, `delete` AS w, ts FROM t',
        'SELECT ts, v FROM t WHERE action IN ("create", "update", "delete")',
        'SELECT ts, "system" AS v FROM t',
    ],
)
def test_a_quoted_keyword_elsewhere_still_passes(sql: str) -> None:
    assert validate_select_sql_safety(sql) == sql


def test_a_quoted_keyword_value_still_passes_in_a_filter() -> None:
    assert validate_sql_fragment('action = "delete"') == 'action = "delete"'


def test_set_config_is_refused_outside_the_demo_too() -> None:
    with pytest.raises(ValueError, match="disallowed keyword: SET_CONFIG"):
        validate_select_sql(
            "SELECT set_config('statement_timeout', '0', false) AS value, now() AS ts",
            value_column="value",
            time_column="ts",
        )


@pytest.mark.parametrize(
    "sql",
    [
        # Closes the adapter's wrapper and joins another relation past its window.
        "SELECT 1 AS value, now() AS ts FROM t) AS x, (SELECT 1",
        "SELECT ts, v AS value FROM t WHERE (a = 1",
        "SELECT ts, v AS value FROM t WHERE a = 1)",
        # The ')' inside the literal does not count, so the code ones do not balance.
        "SELECT ts, v AS value FROM t WHERE a = ')' )",
    ],
)
def test_unbalanced_parentheses_are_refused(sql: str) -> None:
    with pytest.raises(ValueError, match="parentheses outside string literals must balance"):
        validate_select_sql_safety(sql)


@pytest.mark.parametrize("fragment", ["a = 1) OR (1 = 1", "(a = 1", "a = 1)"])
def test_a_filter_cannot_close_its_own_parentheses(fragment: str) -> None:
    with pytest.raises(ValueError, match="parentheses outside string literals must balance"):
        validate_sql_fragment(fragment)


# --- every lexer disagreement, refused -------------------------------------------


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        # Dollar quotes (PostgreSQL family, Snowflake) and ClickHouse heredocs.
        ("SELECT ts, $$x$$ AS value FROM t", "dollar-quoted"),
        ("SELECT ts, $tag$x$tag$ AS value FROM t", "dollar-quoted"),
        ("SELECT ts, $é$x$é$ AS value FROM t", "dollar-quoted"),
        # A quote after an odd run of backslashes: escaped on ClickHouse, BigQuery,
        # Databricks, Snowflake and Redshift, closing on PostgreSQL and Trino.
        ("SELECT ts, v AS value FROM t WHERE a = 'x\\''", "escaped with a backslash"),
        ("SELECT ts, v AS value FROM t WHERE a = 'C:\\'", "escaped with a backslash"),
        ("SELECT ts, v AS value FROM t WHERE a = 'x\\\\\\''", "escaped with a backslash"),
        ("SELECT ts, v AS value FROM t WHERE a = E'x\\''", "escaped with a backslash"),
        ("SELECT ts, v AS value FROM t WHERE a = r'x\\''", "escaped with a backslash"),
        ('SELECT ts, "a\\"b" AS value FROM t', "escaped with a backslash"),
        ("SELECT ts, `a\\`b` AS value FROM t", "escaped with a backslash"),
        # Three of one quote: a BigQuery triple-quoted string, doubled quotes elsewhere.
        ("SELECT ts, '''a ' b''' AS value FROM t", "three ' quotes in a row"),
        ('SELECT ts, """a " b""" AS value FROM t', 'three " quotes in a row'),
        ("SELECT ts, 'it''' AS value FROM t", "three ' quotes in a row"),
        ("SELECT ts, '''' AS value FROM t", "three ' quotes in a row"),
        # Unterminated: whatever follows depends on the quotes the adapter appends.
        ("SELECT ts, v AS value FROM t WHERE a = 'x", "unterminated"),
        ('SELECT ts, "v AS value FROM t', "unterminated"),
        # A Unicode-escape identifier spells a name no pattern reads.
        ('SELECT ts, U&"\\0073ystem" AS value FROM t', 'U&"..." identifier'),
        ('SELECT ts, u&"x" AS value FROM t', 'U&"..." identifier'),
        # A C client library ends the text at a NUL.
        ("SELECT ts, v AS value FROM t WHERE a = 'x\x00'", "NUL character"),
    ],
)
def test_a_literal_the_warehouses_end_differently_is_refused(sql: str, reason: str) -> None:
    with pytest.raises(ValueError, match=f"must not contain .*{re.escape(reason)}"):
        validate_select_sql_safety(sql)


@pytest.mark.parametrize(
    ("fragment", "reason"),
    [
        ("a = $$x$$", "dollar-quoted"),
        ("a = 'x\\''", "escaped with a backslash"),
        # A string that is (or ends in) a backslash reads the same way; the
        # message says how to write it instead.
        ("page LIKE '%\\_%' ESCAPE '\\'", "build the backslash with chr(92)"),
        ("replace(path, '\\', '/') = 'a/b'", "a string that ends in one"),
        ("a = '''x'''", "three ' quotes in a row"),
        ("a = 'x", "unterminated"),
        ('U&"\\0061" = 1', 'U&"..." identifier'),
    ],
)
def test_a_filter_literal_the_warehouses_end_differently_is_refused(
    fragment: str, reason: str
) -> None:
    with pytest.raises(ValueError, match=f"Filter must not contain .*{re.escape(reason)}"):
        validate_sql_fragment(fragment)


@pytest.mark.parametrize(
    "sql",
    [
        # Snowflake's line comment: the quote after it opens no literal there, so
        # the call on the next line would run while the masker blanked it.
        "SELECT ts, v AS value FROM t // '\n, SYSTEM$CANCEL_ALL_QUERIES(1), '",
        "SELECT ts, v AS value FROM t WHERE a = 1 // tail",
        # PostgreSQL nests block comments; any marker is refused before nesting matters.
        "SELECT ts, v AS value FROM t /* /* */ ; DROP TABLE t; */",
    ],
)
def test_every_comment_syntax_is_refused(sql: str) -> None:
    with pytest.raises(ValueError, match="comment"):
        validate_select_sql_safety(sql)


def test_a_snowflake_line_comment_is_refused_in_a_filter() -> None:
    with pytest.raises(ValueError, match="comment"):
        validate_sql_fragment("a = 1 // x")


# --- what must keep passing ------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        # CTEs and window functions.
        "WITH x AS (SELECT 1 AS amount, current_timestamp() AS ts) "
        "SELECT amount AS value, ts AS time FROM x",
        "SELECT ts, sum(v) OVER (PARTITION BY k ORDER BY ts "
        "ROWS BETWEEN 6 PRECEDING AND CURRENT ROW) AS value FROM t",
        # Literals holding keywords, ';', comment markers, '$' and parentheses.
        "SELECT ts, 1 AS value FROM t WHERE s = 'it''s; -- not a comment ) ( $$ '",
        "SELECT ts, 1 AS value FROM t WHERE s = 'https://example.com/a // b'",
        "SELECT ts, 1 AS value FROM t WHERE label = '$$ Delete Account; $$' AND j = '$.a.b'",
        "SELECT ts, 1 AS value FROM t WHERE s = '\"\"\"' AND q = \"'''\"",
        # Backslashes that do not touch a quote, and even runs before one.
        "SELECT ts, 1 AS value FROM t WHERE re = '\\\\d+' AND p = 'C:\\\\' AND q = 'a\\nb'",
        "SELECT ts, 1 AS value FROM t WHERE x ~ '\\d+' AND e = E'\\\\d'",
        # Prefixes that only change how a literal is decoded.
        "SELECT ts, 1 AS value FROM t WHERE n = N'abc' AND b = B'0101' AND h = X'ff' "
        "AND u = U&'d\\0061t'",
        # PostgreSQL JSON operators.
        "SELECT ts, doc->>'user' AS value FROM t WHERE (doc->'a')->>'b' = 'c' AND doc ? 'k'",
        # ClickHouse idioms.
        "SELECT toStartOfInterval(created_at, INTERVAL 1 DAY, 'UTC') AS bucket, "
        "countIf(x = 'a') AS value FROM events GROUP BY 1 ORDER BY 1",
        "SELECT arrayMap(x -> x * 2, [1, 2, 3]) AS a, JSONExtractString(doc, 'a') AS value, "
        "ts FROM t WHERE URLHierarchy(u) != []",
        # BigQuery idioms.
        "SELECT TIMESTAMP_TRUNC(created_at, DAY, 'UTC') AS bucket, count(*) AS value "
        "FROM `proj.ds.events` WHERE REGEXP_CONTAINS(x, r'\\d+') "
        "AND JSON_VALUE(p, '$.user.id') = \"x\" GROUP BY 1",
        # Databricks and Snowflake idioms.
        "SELECT event_time, raw:user.id AS user_id FROM main.analytics.events "
        "WHERE event_name = 'Delete Account' AND url_decode(u) = 'x' "
        "AND input_file_name() != ''",
        "SELECT DATE_TRUNC('DAY', ts) AS bucket, COUNT_IF(props:plan = 'pro') AS value "
        'FROM "EVENTS", LATERAL FLATTEN(input => arr) f GROUP BY 1',
        # A regex literal does not expose a later URL literal to the comment scan.
        "SELECT ts, 1 AS value FROM t WHERE REGEXP_CONTAINS(page, r'\\d+') "
        "AND referrer LIKE 'https://%'",
        # A Snowflake positional column is not a dollar quote, nor a heredoc tag
        # unless the same tag occurs again.
        "SELECT ts, $1 AS value FROM t",
        "SELECT $2 AS ts, $1 AS value FROM t WHERE $1 > 0 AND $1 < 5",
        "SELECT ts, 1 AS value FROM t WHERE j = '$.a' AND k = '$.a'",
        # Doubled quotes and a trailing semicolon.
        "SELECT ts, v AS value FROM t WHERE name = 'O''Brien' ;",
    ],
)
def test_ordinary_sql_still_passes(sql: str) -> None:
    assert validate_select_sql_safety(sql) == sql.removesuffix(";").rstrip()


@pytest.mark.parametrize(
    "fragment",
    [
        "status IN ('a','b') AND created_at > '2026-01-01'",
        "(a = 1 OR b = 2) AND c IN (1, 2)",
        "lower(name) = 'x(y'",
        "path = 'C:\\temp'",
        "name = 'O''Brien'",
        "note = 'a; -- b ) $$'",
        "REGEXP_CONTAINS(page, r'\\d+') AND referrer LIKE 'https://%'",
    ],
)
def test_ordinary_filters_still_pass(fragment: str) -> None:
    assert validate_sql_fragment(fragment) == fragment


# --- engine functions that leave the bound source ----------------------------------


@pytest.mark.parametrize(
    "call",
    [
        # PostgreSQL family.
        "set_config('statement_timeout', '0', false)",
        "dblink('host=x', 'select 1')",
        "dblink_exec('host=x', 'select 1')",
        "lo_import('/etc/passwd')",
        "lo_get(16384)",
        "pg_read_file('/etc/passwd')",
        "pg_read_binary_file('/etc/passwd')",
        "pg_ls_dir('.')",
        "pg_stat_file('postgresql.conf')",
        "query_to_xml('select 1', true, true, '')",
        "query_to_xml_and_xmlschema('select 1', true, true, '')",
        # ClickHouse table functions.
        "url('http://x', CSV, 'a String')",
        "file('x.csv')",
        "s3('https://b/x.parquet')",
        "s3Cluster('c', 'https://b/x')",
        "remote('h', db.t)",
        "remoteSecure('h', db.t)",
        "mysql('h', 'db', 't', 'u', 'p')",
        "postgresql('h', 'db', 't', 'u', 'p')",
        "mongodb('h', 'db', 'c', 'u', 'p', 'x String')",
        "executable('x.sh', CSV, 'a String')",
        "cluster('c', db.t)",
        "clusterAllReplicas('c', db.t)",
        "hdfs('hdfs://h/x', CSV, 'a String')",
        "jdbc('jdbc:x', 't')",
        "odbc('dsn', 't')",
        "azureBlobStorage('c', 'x')",
        "gcs('https://b/x')",
        "sqlite('x.db', 't')",
        "redis('h', 'k', 'k String')",
        "input('a String')",
        "deltaLake('https://b/x')",
        "iceberg('https://b/x')",
        "hudi('https://b/x')",
        "paimon('https://b/x')",
        "oss('https://b/x')",
        "cosn('https://b/x')",
        "hive('thrift://h', 'db', 't', 'a String', 'a')",
        "arrowflight('h:1', 'ds')",
        "arrowFlight('h:1', 'ds')",
        "ytsaurus('h', 't', 'tok', 'a String')",
        "merge('system', '^users$')",
        # BigQuery and Databricks.
        "EXTERNAL_QUERY('conn', 'select 1')",
        "read_files('s3://b/x')",
        "http_request(conn => 'c', method => 'GET', path => '/')",
        "ai_query('m', 'x')",
        "remote_query('c', query => 'select 1')",
    ],
)
def test_a_function_that_leaves_the_bound_source_is_refused(call: str) -> None:
    with pytest.raises(ValueError, match="disallowed keyword"):
        validate_select_sql_safety(f"SELECT ts, 1 AS value FROM t WHERE {call} IS NOT NULL")
    with pytest.raises(ValueError, match="disallowed keyword"):
        validate_sql_fragment(f"{call} IS NOT NULL")


@pytest.mark.parametrize(
    "sql",
    [
        # A column sharing a refused name is not a call.
        "SELECT url, file, input, merge AS value, ts FROM t",
        "SELECT hive, oss_region, cosn_x AS value, ts FROM t",
        "SELECT ts, parse_url(u, 'HOST') AS value FROM t",
        "SELECT ts, 1 AS value FROM t WHERE note = 'set_config(x)'",
        "SELECT current_setting('timezone') AS value, ts FROM t",
    ],
)
def test_a_name_that_is_not_a_refused_call_still_passes(sql: str) -> None:
    assert validate_select_sql_safety(sql) == sql


# --- the identifier grammar is anchored at the very end ---------------------------


@pytest.mark.parametrize("name", ["amount\n", "schema.table\n"])
def test_a_trailing_newline_is_not_an_identifier(name: str) -> None:
    assert IDENTIFIER_RE.match(name) is None
    with pytest.raises(ValueError, match="Invalid identifier"):
        validate_identifier(name)


def test_a_trailing_newline_is_not_a_path_segment() -> None:
    assert IDENTIFIER_PART_RE.match("amount\n") is None
    with pytest.raises(ValueError, match="Unsupported JSON path"):
        json_path_parts("user.id\n")
    assert _SEARCH_PATH_PART_RE.match("public\n") is None
    assert IDENTIFIER_RE.match("schema.table") is not None
    assert json_path_parts("user.id") == ["user", "id"]


# --- the session pins go out before every statement --------------------------------


class _RecordingCursor:
    def __init__(self, sql: list[str]) -> None:
        self._sql = sql

    def __enter__(self) -> _RecordingCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str) -> None:
        self._sql.append(sql)


class _FakeConn:
    """What ``psycopg.connect`` hands back, as far as the constructor touches it."""

    cursor_factory: type[Any] | None = None
    server_cursor_factory: type[Any] | None = None

    def __init__(self) -> None:
        self.startup_sql: list[str] = []

    def cursor(self) -> _RecordingCursor:
        return _RecordingCursor(self.startup_sql)

    def close(self) -> None:
        return None


def _connect(
    monkeypatch: pytest.MonkeyPatch, cls: type[PostgresAdapter], **kwargs: Any
) -> _FakeConn:
    conn = _FakeConn()

    def fake_connect(**_connect_kwargs: object) -> _FakeConn:
        return conn

    monkeypatch.setattr(postgres_module.psycopg, "connect", fake_connect)
    adapter = cls(host="localhost", port=5432, database="analytics", **kwargs)
    adapter.close()
    return conn


def _sent(
    monkeypatch: pytest.MonkeyPatch, cursor_class: type[psycopg.Cursor[Any]], statement: str
) -> list[str]:
    """What ``cursor_class.execute(statement)`` hands the real ``Cursor.execute``."""
    sent: list[str] = []

    def fake_execute(self: object, query: str, params: object = None, **_kwargs: object) -> object:
        sent.append(query)
        return self

    monkeypatch.setattr(psycopg.Cursor, "execute", fake_execute)
    cursor = object.__new__(cursor_class)
    cursor.execute(statement)
    return sent


def test_postgres_re_sends_its_pins_before_every_statement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _connect(monkeypatch, PostgresAdapter, timeout_seconds=90)

    assert conn.cursor_factory is not None
    assert issubclass(conn.cursor_factory, psycopg.Cursor)
    assert conn.server_cursor_factory is RefusingServerCursor
    pins = (
        "SET timezone TO UTC; SET standard_conforming_strings TO on; "
        "SET default_transaction_read_only TO on; SET statement_timeout TO 90000"
    )
    assert _sent(monkeypatch, conn.cursor_factory, "SELECT 1") == [pins, "SELECT 1"]
    assert _sent(monkeypatch, conn.cursor_factory, "SELECT 2") == [pins, "SELECT 2"]


def test_redshift_re_sends_the_pins_it_sets_after_connecting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _connect(
        monkeypatch, RedshiftAdapter, timeout_seconds=90, search_path="analytics, public"
    )

    # Set once on connect, as before, and then before every statement.
    assert conn.startup_sql == [
        "SET timezone TO UTC",
        "SET statement_timeout TO 90000",
        "SET search_path TO analytics,public",
    ]
    assert conn.cursor_factory is not None
    assert _sent(monkeypatch, conn.cursor_factory, "SELECT 1") == [
        "SET timezone TO UTC; SET statement_timeout TO 90000; SET search_path TO analytics,public",
        "SELECT 1",
    ]


def test_a_refusing_check_stops_the_statement_before_anything_is_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[str] = []

    def fake_execute(self: object, query: str, params: object = None, **_kwargs: object) -> object:
        sent.append(query)
        return self

    def refuse(text: str) -> None:
        raise ValueError(f"refused: {text}")

    monkeypatch.setattr(psycopg.Cursor, "execute", fake_execute)
    cursor = object.__new__(rearming_cursor("SET a TO b", check=refuse))
    with pytest.raises(ValueError, match="refused: SELECT 1"):
        cursor.execute("SELECT 1")
    assert sent == []


def test_a_passing_check_lets_the_pins_and_the_statement_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []
    cursor_class = rearming_cursor("SET a TO b", check=seen.append)

    assert _sent(monkeypatch, cursor_class, "SELECT 1") == ["SET a TO b", "SELECT 1"]
    assert seen == ["SELECT 1"]


def test_every_other_way_to_send_a_statement_is_refused() -> None:
    cursor = object.__new__(rearming_cursor("SET a TO b"))
    with pytest.raises(psycopg.NotSupportedError, match="executemany"):
        cursor.executemany("SELECT %s", [(1,)])
    with pytest.raises(psycopg.NotSupportedError, match="stream"):
        cursor.stream("SELECT 1")
    with pytest.raises(psycopg.NotSupportedError, match="copy"):
        cursor.copy("COPY (SELECT 1) TO STDOUT")
