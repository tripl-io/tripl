from __future__ import annotations

import itertools
import math
import re
from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum

from tripl.core.adapters.sql_common import IDENTIFIER_RE
from tripl.core.bucketing import format_utc_literal, to_utc
from tripl.core.warehouse_types import TimeKind, classify_time
from tripl.models.domain_enums import MetricAggregation

# Security validator for user-supplied measure expressions, columns, and sql-kind
# SELECTs used by ``fact`` / ``sql`` metrics, plus the DIALECT-AWARE rendering
# layer the structured (visual) filter compiler builds its SQL with.
#
# Security model (matches the warehouse adapters): IDENTIFIER-ALLOWLIST +
# LITERAL-ESCAPING with NO bound parameters. It validates raw identifiers against
# the allowlist and exposes the literal-quoting helpers for constrained DSLs that
# compile user-entered values into warehouse SQL.
#
# The read-only gate (``validate_select_sql``/``validate_select_sql_safety``/
# ``validate_sql_fragment``) is deliberately DIALECT-AGNOSTIC and is not relaxed
# per dialect: every statement/fragment must clear the same single-read-only-SELECT
# rules on every warehouse. ``lint_dialect_sql`` below only ever *adds* a rejection
# on top of that gate — it can never admit SQL the gate rejected.

# Identifiers are held to the adapters' own grammar (``sql_common.IDENTIFIER_RE``):
# a leading letter/underscore followed by letters/digits/underscores and dots
# (for qualified names). It rejects whitespace, quotes, semicolons, parentheses,
# comment markers, and operators, so injection attempts never reach the SQL string.
_NUMERIC_LITERAL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")

# Aggregations that require a measure column. ``count`` is the only member that
# operates without one (it counts rows via ``count(*)``).
_MEASURE_REQUIRED: frozenset[MetricAggregation] = frozenset(
    {
        MetricAggregation.sum,
        MetricAggregation.avg,
        MetricAggregation.min,
        MetricAggregation.max,
        MetricAggregation.count_distinct,
    }
)

# Statement keywords that make a "read-only SELECT" claim false. Matched
# case-insensitively on word boundaries so an identifier suffix like
# ``updated_at`` does not trip ``update`` (and ``created_at`` does not trip
# ``create``). This set is shared by every SQL-text validator below.
#
# What this list IS: a broad guard against accidental and obvious DDL/DML and
# against query stacking, applied to text the user typed into a query box.
#
# What it is NOT, and must not be described as: a write barrier. It is a keyword
# blocklist, so it only catches writes that are spelled with one of these words.
# It does not stop a write reached through a function call (``setval``,
# ``nextval``) or a lock clause (``FOR SHARE``), which pass today; the function
# list below names the calls that leave the bound source (``lo_create``,
# ``set_config``, ...). Widening this list is not the answer either: bare words
# like ``for`` and ``share`` would reject ordinary SQL (``FROM sales_for_2026``)
# and ordinary values. The barrier is the warehouse credential's own
# privileges, which is the posture ClickHouse states for itself in
# ``ClickHouseAdapter.get_schema_tables``; on PostgreSQL the adapter also pins
# ``default_transaction_read_only=on`` (and its other session settings) before
# every statement as defence in depth.
_FORBIDDEN_SQL_KEYWORDS: tuple[str, ...] = (
    "union",
    "insert",
    "update",
    "delete",
    "drop",
    "alter",
    "create",
    "truncate",
    "grant",
    "revoke",
    "attach",
    "detach",
    "copy",
    "call",
    "exec",
    "execute",
    "use",
    "into",
    "vacuum",
    "system",
)
_FORBIDDEN_SQL_RE = re.compile(
    r"\b(" + "|".join(_FORBIDDEN_SQL_KEYWORDS) + r")\b",
    re.IGNORECASE,
)

# Functions that reach outside the warehouse from inside a plain SELECT, on the
# credential's rights: Databricks' outbound HTTP through a Unity Catalog
# connection, reads of arbitrary storage paths and model calls, and the JVM
# reflection pair; Snowflake's ``SYSTEM$`` functions (some of which cancel
# queries or change account state), Cortex and ``AI_*`` model calls. Matched only
# as a CALL (name, optional space, ``(``), so a column that merely shares the name
# is untouched. Same caveat as above: the credential's grants are the barrier,
# this closes the obvious door.
_FORBIDDEN_SQL_FUNCTIONS: tuple[str, ...] = (
    "http_request",
    "read_files",
    "read_kafka",
    "read_kinesis",
    "read_pubsub",
    "ai_query",
    "remote_query",
    "java_method",
    "reflect",
)
#: Whole families, as patterns: ``SYSTEM$CANCEL_ALL_QUERIES``,
#: ``SNOWFLAKE.CORTEX.COMPLETE``, ``AI_COMPLETE``.
#: Space around the dot still names the function (``SNOWFLAKE.CORTEX . COMPLETE``).
_FORBIDDEN_SQL_FUNCTION_PATTERNS: tuple[str, ...] = (
    r"system\$\w+",
    r"cortex\s*\.\s*\w+",
    r"ai_\w+",
)
# Calls that leave the bound source or the read-only contract on one engine
# family, refused on every source because the gate does not know which engine
# a statement is for (and none of these names means anything else elsewhere).
#
# PostgreSQL, Greenplum and Redshift: ``set_config`` changes a session setting
# for the statements after this one; ``dblink`` opens another database; the
# large-object and server-file functions read the server's disk; the
# ``*_to_xml`` family and ``ts_stat`` / ``ts_rewrite`` run a query given as a
# string, which no scan of the text can read. The hosted demo refuses a longer
# list of its own (``_DEMO_FORBIDDEN_SQL_FUNCTION_PATTERNS``).
#
# ClickHouse table functions that read (or write) somewhere other than the
# bound database: another server, a URL, object storage, a local file, a
# process, another database engine, or every table of another database
# (``merge``). ``URLHierarchy(`` and friends are not matched: a pattern ends
# where the call's parenthesis must begin.
#
# BigQuery's ``EXTERNAL_QUERY`` runs SQL on a Cloud SQL / Spanner connection.
_ENGINE_ESCAPE_FUNCTION_PATTERNS: tuple[str, ...] = (
    r"set_config",
    r"dblink\w*",
    r"lo_\w+",
    r"lo(?:read|write)",
    r"pg_read_(?:binary_)?file",
    r"pg_ls_\w+",
    r"pg_stat_file",
    r"(?:query|cursor|table|schema|database)_to_xml\w*",
    r"ts_stat",
    r"ts_rewrite",
    r"url(?:cluster)?",
    r"file(?:cluster)?",
    r"s3\w*",
    r"remote(?:secure)?",
    r"cluster(?:allreplicas)?",
    r"mysql",
    r"postgresql",
    r"mongodb",
    r"executable",
    r"hdfs\w*",
    r"jdbc",
    r"odbc",
    r"azureblobstorage\w*",
    r"gcs",
    r"sqlite",
    r"redis",
    r"input",
    r"deltalake\w*",
    r"iceberg\w*",
    r"hudi\w*",
    r"paimon\w*",
    r"oss",
    r"cosn",
    r"hive",
    r"arrowflight",
    r"ytsaurus",
    r"merge",
    r"external_query",
)
_FORBIDDEN_FUNCTION_RE = re.compile(
    r"\b("
    + "|".join(
        (
            *_FORBIDDEN_SQL_FUNCTIONS,
            *_FORBIDDEN_SQL_FUNCTION_PATTERNS,
            *_ENGINE_ESCAPE_FUNCTION_PATTERNS,
        )
    )
    + r")\s*\(",
    re.IGNORECASE,
)
# Databricks' ``IDENTIFIER(<string expression>)`` names a function too:
# ``IDENTIFIER('ai_query')('m', 'x')`` or ``IDENTIFIER('ai_' || 'query')(...)``
# calls ``ai_query``, and the name lives in literals the masker blanks (and can
# be built from pieces no pattern sees). So an ``IDENTIFIER(`` with a call
# opening after it (``)`` then ``(``, anywhere later) is refused. Matching the
# exact closing parenthesis is not attempted: past a backslash the text is
# scanned raw, where a ``)`` inside a literal would end the match early. Naming
# a table or a column, ``FROM IDENTIFIER('cat.sch.t')``, passes. Comments are
# refused before this runs, so none can sit between ``)`` and ``(``.
_IDENTIFIER_CALL_RE = re.compile(r"\b(identifier)\s*\((?=.*\)\s*\()", re.IGNORECASE | re.DOTALL)
# A quoted plain name in code (`` `ai_query` ``, ``"SYSTEM$CANCEL_ALL_QUERIES"``,
# `` `system`.users ``) names the same function or database, but the masker
# blanks the inside of every quoted span, so ``_code_view`` puts these names back
# before the denylists are matched. Only a name that is called or qualifies
# another (a ``(`` or a ``.`` follows) is put back: a quoted keyword anywhere
# else is an identifier (or, on BigQuery and Databricks, a string such as
# ``"delete"``) and cannot act as the keyword.
_QUOTED_NAME_SPAN_RE = re.compile(r'([`"])([A-Za-z_][A-Za-z0-9_$]*)\1(?=\s*[.(])')

# Functions the DEMO WAREHOUSE's reader may not call, on top of the list above.
# Every visitor of a public demo shares one reader role on a database that sits
# on tripl's own PostgreSQL server, so a call that is harmless on a customer's
# warehouse (their credential, their server) reaches other visitors and tripl
# here: changing session settings for the statements after it (``set_config``),
# seeing or cancelling other sessions of the role, holding advisory locks,
# sleeping on a connection, reading server files, opening large objects or
# other databases, writing to the WAL from a read-only transaction
# (``pg_logical_emit_message``). ``DemoPostgresAdapter`` checks every statement it runs
# against this, so scans, fact tables, SQL metrics and previews of a ``demo``
# source are all covered without each schema knowing its source's type.
# The ``*_to_xml`` family and ``ts_stat`` / ``ts_rewrite`` run a query given
# as TEXT, so a string literal can carry any of the calls above past a gate
# that skips literals: hence ``check_demo_warehouse_sql`` scans the literals too.
# ``current_setting`` (reading a setting) stays allowed. A name matches as a
# whole word, not only before ``(``: a comment between a name and its
# parenthesis is still a call, and no warehouse column has one of these names.
# This list is the second layer: the first is the privileges ``migrate`` takes
# from the reader (``demo_warehouse.provision.REVOKED_FUNCTION_PATTERNS``),
# which hold whatever text reaches the server.
_DEMO_FORBIDDEN_SQL_FUNCTION_PATTERNS: tuple[str, ...] = (
    r"set_config",
    r"pg_cancel_backend",
    r"pg_terminate_backend",
    r"pg_(?:try_)?advisory\w*",
    r"pg_stat_get_\w+",
    r"pg_lock_status",
    r"pg_(?:safe_snapshot_)?blocking_pids",
    r"pg_isolation_test_session_is_blocked",
    r"pg_sleep\w*",
    r"lo_\w+",
    r"lo(?:read|write)",
    r"dblink\w*",
    r"pg_read_(?:binary_)?file",
    r"pg_ls_\w+",
    r"pg_stat_file",
    r"pg_reload_conf",
    r"pg_rotate_logfile",
    r"pg_notify",
    r"pg_logical_emit_message",
    r"(?:query|cursor|table|schema|database)_to_xml\w*",
    r"ts_stat",
    r"ts_rewrite",
)
_DEMO_FORBIDDEN_FUNCTION_RE = re.compile(
    r"\b(" + "|".join(_DEMO_FORBIDDEN_SQL_FUNCTION_PATTERNS) + r")\b",
    re.IGNORECASE,
)
# Relations the demo reader may not read: other sessions' query text and locks.
_DEMO_FORBIDDEN_RELATION_RE = re.compile(r"\b(pg_stat_activity|pg_locks)\b", re.IGNORECASE)
# A double-quoted plain name: ``"pg_sleep"(1)`` calls ``pg_sleep``.
_QUOTED_PLAIN_NAME_RE = re.compile(r'"([A-Za-z_][A-Za-z0-9_$]*)"')
# A Unicode-escape identifier (``U&"\0070g_sleep"``) spells a name no pattern sees.
_UNICODE_IDENTIFIER_RE = re.compile(r'u&"', re.IGNORECASE)
# A dollar-quoted string (``$$...$$``, ``$tag$...$tag$``): a quote no other
# scanner here knows, so the text around it cannot be told from code.
# A tag may hold any non-ASCII character, as in PostgreSQL's lexer (``scan.l``:
# ``dolq_start [A-Za-z\200-\377_]``), which Redshift and Greenplum share:
# ``$é$...$é$`` and ``$тег$...$тег$`` are dollar quotes too.
_DOLLAR_QUOTE_RE = re.compile(r"\$(?:[A-Za-z_\u0080-\U0010FFFF][A-Za-z0-9_\u0080-\U0010FFFF]*)?\$")
# Comment markers a demo statement may not carry (``#`` is not one in PostgreSQL).
_DEMO_COMMENT_MARKERS: tuple[str, ...] = ("--", "/*", "*/")
# Anything after a ``;``. A statement sent without parameters runs in the
# simple query protocol, which runs every statement in the text: a ``SET``
# after the first would hold for the rest of the text, past the pins sent
# before it. Saved SQL is already one statement (``validate_select_sql_safety``),
# but this gate holds for every statement the adapter sends, and a literal's
# ``;`` is refused too (the same reason names are matched inside literals). A
# trailing ``;`` ends the one statement and is harmless.
_DEMO_SECOND_STATEMENT_RE = re.compile(r";\s*\S")
# What a demo statement may start with: a query. Every statement the adapter
# sends is a ``SELECT`` or ``WITH ... SELECT``; any other statement is a way
# past the checks above that no privilege holds: ``NOTIFY`` reaches other
# sessions without ``pg_notify``, ``DO`` runs PL/pgSQL that builds a name out
# of pieces this scan cannot join, ``SET`` / ``PREPARE`` / ``DECLARE ... WITH
# HOLD`` / ``LISTEN`` leave state on the connection. A ``WITH`` that ends in a
# write is refused by the read-only transaction and the reader's grants, except
# a ``MERGE`` whose every branch is ``DO NOTHING``: it writes nothing, so both
# pass it, yet it holds a row-exclusive lock on the table for its whole run.
# :data:`_DEMO_MERGE_RE` refuses it.
_DEMO_STATEMENT_START_RE = re.compile(r"\A[\s(]*(?:select|with)\b", re.IGNORECASE)
# ``MERGE INTO``, anywhere (top level after a ``WITH``, or in a CTE).
_DEMO_MERGE_RE = re.compile(r"\bmerge\s+into\b", re.IGNORECASE)


# Fragment-only forbidden set: everything ``validate_select_sql_safety`` rejects
# PLUS ``select`` and ``with``. A stored row filter is a boolean WHERE expression
# that must never embed a query, so a correlated subquery (``user_id IN (SELECT
# ...)``) or a CTE (``WITH ...``) is rejected. Same word-boundary construction as
# ``_FORBIDDEN_SQL_RE``, so identifiers like ``selected_count`` / ``is_selected``
# / ``created_with`` do not trip it.
_FORBIDDEN_FRAGMENT_KEYWORDS: tuple[str, ...] = (*_FORBIDDEN_SQL_KEYWORDS, "select", "with")
_FORBIDDEN_FRAGMENT_RE = re.compile(
    r"\b(" + "|".join(_FORBIDDEN_FRAGMENT_KEYWORDS) + r")\b",
    re.IGNORECASE,
)

# Comment markers that can hide trailing injection from a naive scan. ``//``
# starts a line comment on Snowflake: a quote after it opens no literal there,
# but it does for the masker, which would then blank the code on the next line.
_COMMENT_MARKERS: tuple[str, ...] = ("--", "/*", "*/", "#", "//")

# String and quoted-identifier delimiters, shared by the two scanners below
# (``_find_top_level_keyword`` and ``_mask_quoted_spans``) so they cannot drift
# apart: one decides where a clause keyword is, the other decides what the text
# gates are allowed to look at, and a disagreement between them is a hole.
_QUOTE_CHARS: tuple[str, ...] = ("'", '"', "`")

_FROM_RE = re.compile(r"\bfrom\b", re.IGNORECASE)


class SqlDialect(StrEnum):
    """The warehouse SQL dialect a fragment/statement is compiled for."""

    clickhouse = "clickhouse"
    postgres = "postgres"
    bigquery = "bigquery"
    databricks = "databricks"
    snowflake = "snowflake"
    greenplum = "greenplum"
    redshift = "redshift"
    trino = "trino"
    athena = "athena"


#: Trino SQL engines: Trino itself, and Athena engine version 3.
TRINO_DIALECTS = frozenset({SqlDialect.trino, SqlDialect.athena})

#: Dialects that read a string literal as PostgreSQL does under
#: ``standard_conforming_strings`` (their adapters pin it): a backslash is data,
#: and a quote is escaped only by doubling it. Trino's literal has no escape
#: sequence at all, so it reads one the same way.
_STANDARD_STRING_DIALECTS = frozenset({SqlDialect.postgres, SqlDialect.greenplum, *TRINO_DIALECTS})

#: Dialects whose adapter compares against an explicit-offset ``TIMESTAMPTZ``
#: literal in a session pinned to UTC.
_TIMESTAMPTZ_DIALECTS = frozenset({SqlDialect.postgres, SqlDialect.greenplum, SqlDialect.redshift})


#: ``DataSource.db_type`` -> dialect. The synthetic demo warehouse mimics ClickHouse
#: semantics (the frontend's ``sql-dialects.ts`` maps it the same way), so it compiles
#: as ClickHouse rather than getting a fourth spelling of every rule.
_DB_TYPE_DIALECT: dict[str, SqlDialect] = {
    "clickhouse": SqlDialect.clickhouse,
    "postgres": SqlDialect.postgres,
    "greenplum": SqlDialect.greenplum,
    "redshift": SqlDialect.redshift,
    "bigquery": SqlDialect.bigquery,
    "databricks": SqlDialect.databricks,
    "snowflake": SqlDialect.snowflake,
    "trino": SqlDialect.trino,
    "athena": SqlDialect.athena,
    "synthetic": SqlDialect.clickhouse,
    # Both demo warehouse engines read PostgreSQL SQL: the warehouse is one, and
    # the in-memory engine evaluates PostgreSQL's quoting too.
    "demo": SqlDialect.postgres,
}

#: ClickHouse, BigQuery and Databricks back-tick identifiers; PostgreSQL,
#: Snowflake and Trino double-quote them (a double-quoted token is a STRING
#: literal on Databricks, and a back-quote is a syntax error on Snowflake and
#: Trino).
_IDENTIFIER_QUOTE: dict[SqlDialect, str] = {
    SqlDialect.clickhouse: "`",
    SqlDialect.bigquery: "`",
    SqlDialect.databricks: "`",
    SqlDialect.postgres: '"',
    SqlDialect.snowflake: '"',
    SqlDialect.greenplum: '"',
    SqlDialect.redshift: '"',
    SqlDialect.trino: '"',
    SqlDialect.athena: '"',
}

#: A value must LOOK like a date/timestamp before we try to parse it as one, so a
#: plain string such as ``2026`` or ``12-34`` is never silently retyped.
_TIMESTAMP_TEXT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([ T].*)?$")

# BigQuery literal renderings (mirrors ``bigquery._DATETIME_LITERAL_FMT`` /
# ``_DATE_LITERAL_FMT``): DATETIME is a zone-less wall clock and REJECTS an offset.
_BQ_DATETIME_LITERAL_FMT = "%Y-%m-%d %H:%M:%S.%f"
_BQ_DATE_LITERAL_FMT = "%Y-%m-%d"

# `date_trunc(` followed by a STRING first argument. That is the ClickHouse/Postgres
# spelling; GoogleSQL's DATE_TRUNC takes (date_expr, date_part) and answers this form
# with "A valid date part name is required but found <column>" (verified on ZetaSQL).
_DATE_TRUNC_STRING_FIRST_RE = re.compile(r"\bdate_trunc\s*\(\s*['\"]", re.IGNORECASE)
_BACKTICK_RE = re.compile(r"`")


def _fn_re(name: str) -> re.Pattern[str]:
    """A call to ``name(`` — matched case-insensitively (PG and BigQuery both fold)."""
    return re.compile(rf"\b{re.escape(name)}\s*\(", re.IGNORECASE)


_CLICKHOUSE_BUCKET_HINT = (
    "Use toStartOfInterval(<time column>, INTERVAL 1 DAY, 'UTC') for a ClickHouse source."
)
_POSTGRES_BUCKET_HINT = (
    "Use date_bin(INTERVAL '1 day', <time column>, TIMESTAMPTZ '1970-01-01 00:00:00+00:00') "
    "for a PostgreSQL source."
)
#: Greenplum (PostgreSQL 9.4 / 12) and Redshift (PostgreSQL 8.0) predate date_bin.
_DATE_TRUNC_BUCKET_HINT = "Use date_trunc('day', <time column>) for a {engine} source."
_BIGQUERY_BUCKET_HINT = "Use TIMESTAMP_TRUNC(<time column>, DAY, 'UTC') for a BigQuery source."
_DATABRICKS_BUCKET_HINT = "Use date_trunc('DAY', <time column>) for a Databricks source."
_SNOWFLAKE_BUCKET_HINT = (
    "Use DATE_TRUNC('DAY', <time column>) or TIME_SLICE(<time column>, 1, 'DAY') "
    "for a Snowflake source."
)

_TRINO_BUCKET_HINT = "Use date_trunc('day', <time column>) for a {engine} source."

#: ``count(*) FILTER (WHERE ...)``: an aggregate's FILTER clause, which Redshift
#: (PostgreSQL 8.0) never gained.
_FILTER_CLAUSE_RE = re.compile(r"\)\s*filter\s*\(\s*where\b", re.IGNORECASE)


def _postgres_family_rules(
    engine: str, *, filter_clause: bool
) -> tuple[tuple[re.Pattern[str], str], ...]:
    """The rules for a PostgreSQL-protocol engine older than PostgreSQL 14."""
    hint = _DATE_TRUNC_BUCKET_HINT.format(engine=engine)
    count_if = (
        "count(*) FILTER (WHERE <condition>)"
        if filter_clause
        else "count(CASE WHEN <condition> THEN 1 END)"
    )
    rules: list[tuple[re.Pattern[str], str]] = [
        (
            _fn_re("date_bin"),
            f"date_bin was added in PostgreSQL 14 and does not exist on {engine}. {hint}",
        ),
        (
            _fn_re("TIMESTAMP_TRUNC"),
            f"TIMESTAMP_TRUNC is a BigQuery function and does not exist on {engine}. {hint}",
        ),
        (
            _fn_re("toStartOfInterval"),
            f"toStartOfInterval is a ClickHouse function and does not exist on {engine}. {hint}",
        ),
        (
            _fn_re("countIf"),
            f"countIf is a ClickHouse function and does not exist on {engine}. Use {count_if}.",
        ),
        (
            _fn_re("parseDateTime64BestEffort"),
            "parseDateTime64BestEffort is a ClickHouse function and does not exist on "
            f"{engine}. Use a typed literal such as TIMESTAMPTZ '2026-01-01 00:00:00+00:00'.",
        ),
        (
            _BACKTICK_RE,
            f'{engine} does not accept back-quoted identifiers. Use double quotes: "my column".',
        ),
    ]
    if not filter_clause:
        rules.append(
            (
                _FILTER_CLAUSE_RE,
                f"{engine} has no aggregate FILTER (WHERE ...) clause. Fold the condition "
                "into the aggregate instead: count(CASE WHEN <condition> THEN 1 END).",
            )
        )
    return tuple(rules)


def _trino_family_rules(engine: str) -> tuple[tuple[re.Pattern[str], str], ...]:
    """The rules for Trino and for Athena, which runs Trino SQL (verified on Trino 483)."""
    hint = _TRINO_BUCKET_HINT.format(engine=engine)
    return (
        (
            _fn_re("toStartOfInterval"),
            f"toStartOfInterval is a ClickHouse function and does not exist on {engine}. {hint}",
        ),
        (
            _fn_re("date_bin"),
            f"date_bin is a PostgreSQL function and does not exist on {engine}. {hint}",
        ),
        (
            _fn_re("TIMESTAMP_TRUNC"),
            f"TIMESTAMP_TRUNC is a BigQuery function and does not exist on {engine}. {hint}",
        ),
        (
            _fn_re("TIMESTAMP_BUCKET"),
            f"TIMESTAMP_BUCKET is a BigQuery function and does not exist on {engine}. {hint}",
        ),
        (
            _fn_re("TIME_SLICE"),
            f"TIME_SLICE is a Snowflake function and does not exist on {engine}. {hint}",
        ),
        (
            _fn_re("countIf"),
            f"countIf is a ClickHouse function and does not exist on {engine}. Use "
            "count_if(<condition>).",
        ),
        (
            _fn_re("parseDateTime64BestEffort"),
            "parseDateTime64BestEffort is a ClickHouse function and does not exist on "
            f"{engine}. Use a typed literal such as TIMESTAMP '2026-01-01 00:00:00 UTC'.",
        ),
        (
            _BACKTICK_RE,
            f'{engine} does not accept back-quoted identifiers. Use double quotes: "my column".',
        ),
    )


#: Per-dialect "this cannot run here" rules, each verified against a live engine so a
#: valid query is never flagged. Ordered most-specific first.
_DIALECT_RULES: dict[SqlDialect, tuple[tuple[re.Pattern[str], str], ...]] = {
    SqlDialect.bigquery: (
        (
            _DATE_TRUNC_STRING_FIRST_RE,
            "BigQuery (GoogleSQL) has no date_trunc('<part>', <timestamp>): its DATE_TRUNC "
            f"takes (date_expr, date_part), not a leading string. {_BIGQUERY_BUCKET_HINT}",
        ),
        (
            _fn_re("toStartOfInterval"),
            "toStartOfInterval is a ClickHouse function and does not exist on BigQuery. "
            f"{_BIGQUERY_BUCKET_HINT}",
        ),
        (
            _fn_re("date_bin"),
            "date_bin is a PostgreSQL function and does not exist on BigQuery. "
            f"{_BIGQUERY_BUCKET_HINT}",
        ),
        (
            _fn_re("parseDateTime64BestEffort"),
            "parseDateTime64BestEffort is a ClickHouse function and does not exist on "
            "BigQuery. Use a typed literal such as TIMESTAMP '2026-01-01 00:00:00+00:00'.",
        ),
    ),
    SqlDialect.databricks: (
        (
            _fn_re("toStartOfInterval"),
            "toStartOfInterval is a ClickHouse function and does not exist on Databricks. "
            f"{_DATABRICKS_BUCKET_HINT}",
        ),
        (
            _fn_re("date_bin"),
            "date_bin is a PostgreSQL function and does not exist on Databricks. "
            f"{_DATABRICKS_BUCKET_HINT}",
        ),
        (
            _fn_re("TIMESTAMP_TRUNC"),
            "TIMESTAMP_TRUNC is a BigQuery function and does not exist on Databricks. "
            f"{_DATABRICKS_BUCKET_HINT}",
        ),
        (
            _fn_re("TIMESTAMP_BUCKET"),
            "TIMESTAMP_BUCKET is a BigQuery function and does not exist on Databricks. "
            f"{_DATABRICKS_BUCKET_HINT}",
        ),
        (
            _fn_re("countIf"),
            "countIf is a ClickHouse function and does not exist on Databricks. Use "
            "count_if(<condition>).",
        ),
        (
            _fn_re("parseDateTime64BestEffort"),
            "parseDateTime64BestEffort is a ClickHouse function and does not exist on "
            "Databricks. Use a typed literal such as TIMESTAMP '2026-01-01 00:00:00+00:00'.",
        ),
    ),
    SqlDialect.snowflake: (
        (
            _fn_re("toStartOfInterval"),
            "toStartOfInterval is a ClickHouse function and does not exist on Snowflake. "
            f"{_SNOWFLAKE_BUCKET_HINT}",
        ),
        (
            _fn_re("date_bin"),
            "date_bin is a PostgreSQL function and does not exist on Snowflake. "
            f"{_SNOWFLAKE_BUCKET_HINT}",
        ),
        (
            _fn_re("TIMESTAMP_TRUNC"),
            "TIMESTAMP_TRUNC is a BigQuery function and does not exist on Snowflake. "
            f"{_SNOWFLAKE_BUCKET_HINT}",
        ),
        (
            _fn_re("TIMESTAMP_BUCKET"),
            "TIMESTAMP_BUCKET is a BigQuery function and does not exist on Snowflake. "
            f"{_SNOWFLAKE_BUCKET_HINT}",
        ),
        (
            _fn_re("countIf"),
            "countIf is a ClickHouse function and does not exist on Snowflake. Use "
            "COUNT_IF(<condition>).",
        ),
        (
            _fn_re("parseDateTime64BestEffort"),
            "parseDateTime64BestEffort is a ClickHouse function and does not exist on "
            "Snowflake. Use a typed value such as "
            "'2026-01-01 00:00:00 +00:00'::TIMESTAMP_TZ.",
        ),
        (
            _BACKTICK_RE,
            'Snowflake does not accept back-quoted identifiers. Use double quotes: "my column".',
        ),
    ),
    SqlDialect.postgres: (
        (
            _fn_re("TIMESTAMP_TRUNC"),
            "TIMESTAMP_TRUNC is a BigQuery function and does not exist on PostgreSQL. "
            f"{_POSTGRES_BUCKET_HINT}",
        ),
        (
            _fn_re("TIMESTAMP_BUCKET"),
            "TIMESTAMP_BUCKET is a BigQuery function and does not exist on PostgreSQL. "
            f"{_POSTGRES_BUCKET_HINT}",
        ),
        (
            _fn_re("toStartOfInterval"),
            "toStartOfInterval is a ClickHouse function and does not exist on PostgreSQL. "
            f"{_POSTGRES_BUCKET_HINT}",
        ),
        (
            _fn_re("countIf"),
            "countIf is a ClickHouse function and does not exist on PostgreSQL. Use "
            "count(*) FILTER (WHERE <condition>).",
        ),
        (
            _fn_re("parseDateTime64BestEffort"),
            "parseDateTime64BestEffort is a ClickHouse function and does not exist on "
            "PostgreSQL. Use a typed literal such as TIMESTAMPTZ "
            "'2026-01-01 00:00:00+00:00'.",
        ),
        (
            _BACKTICK_RE,
            'PostgreSQL does not accept back-quoted identifiers. Use double quotes: "my column".',
        ),
    ),
    SqlDialect.greenplum: _postgres_family_rules("Greenplum", filter_clause=True),
    SqlDialect.redshift: _postgres_family_rules("Redshift", filter_clause=False),
    SqlDialect.trino: _trino_family_rules("Trino"),
    SqlDialect.athena: _trino_family_rules("Athena"),
    SqlDialect.clickhouse: (
        (
            _fn_re("TIMESTAMP_TRUNC"),
            "TIMESTAMP_TRUNC is a BigQuery function and does not exist on ClickHouse. "
            f"{_CLICKHOUSE_BUCKET_HINT}",
        ),
        (
            _fn_re("TIMESTAMP_BUCKET"),
            "TIMESTAMP_BUCKET is a BigQuery function and does not exist on ClickHouse. "
            f"{_CLICKHOUSE_BUCKET_HINT}",
        ),
        (
            _fn_re("date_bin"),
            "date_bin is a PostgreSQL function and does not exist on ClickHouse. "
            f"{_CLICKHOUSE_BUCKET_HINT}",
        ),
    ),
}


def dialect_for_db_type(db_type: str) -> SqlDialect:
    """Map a ``DataSource.db_type`` onto the dialect its SQL must be compiled for."""
    dialect = _DB_TYPE_DIALECT.get(db_type)
    if dialect is None:
        msg = f"Unsupported warehouse db_type: {db_type!r}"
        raise ValueError(msg)
    return dialect


def _is_word_char(char: str) -> bool:
    return char.isalnum() or char == "_"


def _keyword_at(sql: str, index: int, keyword: str) -> bool:
    """Whether ``keyword`` starts at ``index`` with SQL-ish word boundaries."""
    end = index + len(keyword)
    if sql[index:end].lower() != keyword:
        return False
    if index > 0 and _is_word_char(sql[index - 1]):
        return False
    return end >= len(sql) or not _is_word_char(sql[end])


def _find_top_level_keyword(sql: str, keyword: str, *, start: int = 0) -> int | None:
    """Find a keyword at parenthesis depth 0, ignoring quoted spans."""
    depth = 0
    quote: str | None = None
    keyword = keyword.lower()
    i = start
    while i < len(sql):
        char = sql[i]

        if quote is not None:
            if char == quote:
                # SQL string/identifier escaping commonly doubles the quote
                # character. Skip the escaped pair so the span stays quoted.
                if i + 1 < len(sql) and sql[i + 1] == quote:
                    i += 2
                    continue
                quote = None
            i += 1
            continue

        if char in _QUOTE_CHARS:
            quote = char
            i += 1
            continue
        if char == "(":
            depth += 1
            i += 1
            continue
        if char == ")":
            depth = max(0, depth - 1)
            i += 1
            continue
        if depth == 0 and _keyword_at(sql, i, keyword):
            return i
        i += 1
    return None


def _clickhouse_heredoc_starts(sql: str) -> frozenset[int]:
    """The offsets of every ``$`` in ``sql`` that ClickHouse reads as a heredoc.

    ClickHouse's lexer takes ANY text from a ``$`` to the next ``$`` as the tag,
    digits, spaces and punctuation included (``$1$``, ``$x y$``, ``$ $``), and
    opens a heredoc when that tag occurs again after it. ``_DOLLAR_QUOTE_RE``
    only knows PostgreSQL's tags, so ``$1$'$1$`` was a lone quote to the gate and
    a one-character heredoc to ClickHouse. A tag holds no ``$`` of its own, so
    its later occurrence also runs from one ``$`` to the very next: comparing the
    spans between consecutive ``$`` finds every heredoc in one pass. The answer
    counts every ``$``, those inside literals too, as ClickHouse's search for
    the closing tag does; callers only ask about a ``$`` outside a literal.
    """
    dollars = [index for index, char in enumerate(sql) if char == "$"]
    tags = [sql[start : end + 1] for start, end in itertools.pairwise(dollars)]
    last_seen = {tag: position for position, tag in enumerate(tags)}
    # The closing tag is searched for after the opening one ends, so the span
    # that starts at the opening tag's own closing ``$`` does not count.
    return frozenset(
        dollars[position] for position, tag in enumerate(tags) if last_seen[tag] >= position + 2
    )


def _mask_quoted_spans(sql: str) -> str:
    """Blank the INSIDE of every closed quoted span, preserving length.

    The text gates below scan raw SQL for comment markers, ``;`` and forbidden
    keywords. Without this they scan the DATA as well as the code, and ordinary
    values are rejected as attacks: ``event_name IN ('Delete Account')`` trips
    ``DELETE``, ``'Sign in with Apple'`` trips ``WITH``, ``'#launch'`` trips the
    ``#`` comment marker, ``'call-center'`` trips ``CALL`` because ``-`` is a word
    boundary. None of those can execute anything — a keyword inside a closed
    literal is a string, and a ``;`` inside one cannot stack a statement.

    Length is preserved (interior characters become spaces, the quotes stay) so a
    caller can keep indexing the ORIGINAL text by offsets taken from the masked
    copy; ``validate_select_sql_safety`` relies on that to slice its trailing
    semicolon off the real statement.

    The state machine is the one ``_find_top_level_keyword`` already uses: the
    same delimiters, and the same rule that a doubled delimiter is an escape that
    keeps the span open.

    An UNTERMINATED span is deliberately left unmasked and scanned raw: nothing
    can be hidden behind a quote that never closes.

    A span's own quote after an ODD run of backslashes stops the masking there,
    and everything from that span on is scanned raw. The engines disagree about
    it: ClickHouse, BigQuery and Databricks read ``\\'`` as an escaped quote,
    PostgreSQL reads a backslash followed by the closing quote. Each reading can
    end the span where the other does not, so the text after it may be code for
    one of them. Under the doubling rule alone, ``'x\\'' ; DROP TABLE t ; SELECT
    'y'`` was masked whole while the backslash engines ran ``; DROP TABLE t ;``
    as code. Any other backslash run ends the span where a plain one ends on
    every engine (an even run escapes itself in pairs, and one before another
    character escapes that character), so the masking goes on past it: a regex
    literal such as ``r'\\d+'`` does not expose a later ``'https://...'`` to the
    comment scan.

    The gate is dialect-agnostic, so the doubled-delimiter rule has to be right
    for a dialect that does NOT have it (BigQuery reads ``'a''b'`` as two adjacent
    literals, not one). It is: a doubled pair is adjacent by definition, so the
    text this masks always sits between two delimiters with no delimiter between
    them, and under the alternating reading that region is the inside of a literal
    too — only WHICH literal it belongs to differs. So text this masks is literal
    content on every one of the three engines and cannot be code on any of them;
    the engines differ only in whether they see one literal or two adjacent ones.

    Two more quotes stop the masking the same way, because the doubling rule
    does not know them: a DOLLAR QUOTE outside a span (``$$...$$``,
    ``$tag$...$tag$`` on PostgreSQL, Greenplum, Redshift and Snowflake, and any
    ClickHouse heredoc, see ``_clickhouse_heredoc_starts``) and a
    run of THREE OR MORE of one delimiter (BigQuery's triple-quoted strings,
    ``'''...'''`` and the double-quote form). Inside either, a lone ``'``
    opened a mask span that ran to the next ``'``, so ``SELECT $$'$$ AS v) AS a;
    DELETE FROM t; SELECT * FROM (SELECT $$'$$ AS v`` was masked across the ``;``
    and the ``DELETE`` while the engine ran three statements.

    Scanning the rest raw keeps the keyword, ``;`` and comment scans honest, and
    their messages name what they found. The gates then refuse every one of
    these constructs anyway (``_literal_bounds_problem``), because a raw scan
    cannot say which parentheses are code.
    """
    chars = list(sql)
    length = len(sql)
    heredocs = _clickhouse_heredoc_starts(sql)
    i = 0
    while i < length:
        if sql[i] not in _QUOTE_CHARS:
            if sql[i] == "$" and (i in heredocs or _DOLLAR_QUOTE_RE.match(sql, i)):
                # A dollar quote: where it ends is a rule this scan does not
                # follow, so the rest is scanned raw.
                break
            i += 1
            continue
        quote = sql[i]
        if sql.startswith(quote * 3, i):
            # BigQuery opens a triple-quoted string here; the doubling rule
            # reads an empty literal and a new span.
            break
        start = i
        i += 1
        closed = False
        ambiguous = False
        while i < length:
            if sql[i] == "\\":
                run_end = i
                while run_end < length and sql[run_end] == "\\":
                    run_end += 1
                if (run_end - i) % 2 and run_end < length and sql[run_end] == quote:
                    ambiguous = True
                    break
                i = run_end
                continue
            if sql[i] != quote:
                i += 1
                continue
            if i + 1 < length and sql[i + 1] == quote:
                if sql.startswith(quote * 3, i):
                    # Three or more in a row: BigQuery can close this literal
                    # and open a triple-quoted one, which ends elsewhere.
                    ambiguous = True
                    break
                i += 2
                continue
            closed = True
            i += 1
            break
        if ambiguous:
            # Where this span ends depends on the engine; scan the rest raw.
            break
        if closed:
            # i - 1 is the closing delimiter; blank strictly between the pair.
            for index in range(start + 1, i - 1):
                chars[index] = " "
    return "".join(chars)


def _code_view(sql: str, masked: str) -> str:
    """``masked`` with every called or qualifying quoted plain name unquoted.

    ``masked`` is ``_mask_quoted_spans(sql)`` (same length). A quoted plain name
    whose opening delimiter survived the mask is code, not text inside a string
    literal, so it is unquoted before the denylists are matched: Databricks
    resolves `` `ai_query`(...) `` and Snowflake ``"SYSTEM$CANCEL_ALL_QUERIES"(...)``
    to the functions the list refuses, and ClickHouse reads `` `system`.users ``
    as ``system.users``. The result is for matching only; its offsets do not
    line up with ``sql``.

    The name goes back between spaces: engines split ``FROM`system`.users`` and
    ``SELECT"set_config"(...)`` at the quote, and without the spaces the view
    would read ``FROMsystem`` and ``SELECTset_config``, where no ``\\b`` matches.
    """
    pieces: list[str] = []
    last = 0
    for match in _QUOTED_NAME_SPAN_RE.finditer(sql):
        if masked[match.start()] != match.group(1):
            continue  # inside a string literal: data, not a name
        pieces.append(masked[last : match.start()])
        pieces.append(f" {match.group(2)} ")
        last = match.end()
    pieces.append(masked[last:])
    return "".join(pieces)


def _forbidden_code(code: str, keywords: re.Pattern[str]) -> re.Match[str] | None:
    """The first denylisted keyword or function call in ``code`` (a ``_code_view``).

    A called ``IDENTIFIER(...)`` is refused as well (see ``_IDENTIFIER_CALL_RE``).
    """
    return (
        keywords.search(code)
        or _FORBIDDEN_FUNCTION_RE.search(code)
        or _IDENTIFIER_CALL_RE.search(code)
    )


# The reasons ``_literal_bounds_problem`` gives, worded for the person who wrote
# the SQL: each says why the construct is refused and what to write instead.
_DISAGREE = "warehouses disagree on where it ends, so its text cannot be told from code."
_TRIPLE = "BigQuery opens a triple-quoted string there and other warehouses do not."
_QUOTE_IN_STRING = (
    "Write a quote inside a string doubled ('it''s'), or on BigQuery and Databricks "
    'inside the other kind of quote ("it\'s").'
)
# ``'\'`` reads as an escaped quote on half the warehouses, so a string that
# ends in a backslash is refused with the escaped quote; say how to write one.
_BACKSLASH_AT_END = (
    "For a string that ends in a backslash (ESCAPE '\\', replace(x, '\\', '/')), "
    "build the backslash with chr(92) (char(92) on ClickHouse) or pick another "
    "escape character, such as ESCAPE '!'."
)
_UNBALANCED = "parentheses outside string literals must balance."
_ESCAPED_NAME = (
    "ClickHouse and BigQuery decode escapes in quoted names (`sys\\x74em` is system), "
    "so the read-only check cannot read the name. Spell it without a backslash."
)
# What follows a called or qualifying name: ``"db".t``, ``"fn"(...)``.
_QUALIFIER_OR_CALL_RE = re.compile(r"\s*[.(]")


def _literal_bounds_problem(sql: str) -> str | None:  # noqa: C901
    """What makes engines disagree about where ``sql``'s literals end, else ``None``.

    The text gates read ``_mask_quoted_spans``' view, which takes a closed quoted
    span for data. That is only sound where every warehouse ends the span at the
    same character, because the gate does not know which warehouse a statement
    is for. So the constructs that move a literal's end from one engine to
    another are refused outright rather than read one way:

    * A quote preceded by an ODD run of backslashes. ClickHouse, BigQuery,
      Databricks, Snowflake and Redshift read ``\\'`` as an escaped quote;
      PostgreSQL (``standard_conforming_strings``), Greenplum, Trino and Athena
      read a backslash and then the closing quote; ``E'...'`` and raw ``r'...'``
      strings flip the rule per literal. An EVEN run consumes itself in pairs
      on the escaping engines, so the quote after it means the same everywhere:
      ``'\\\\d+'`` and ``'C:\\\\'`` are fine.
    * A run of three of the same quote: BigQuery opens a triple-quoted string
      there, which a lone quote inside does not end; every other engine reads
      doubled quotes. A doubled pair on its own is safe: BigQuery reads ``'a''b'``
      as two adjacent literals, the others as one, and no character between the
      pair is code under either reading.
    * A dollar quote or ClickHouse heredoc (``$$...$$``, ``$tag$...$tag$``,
      ``$1$...$1$``) outside a literal: a lone quote inside it would open a span
      for the masker that the engine never sees.
    * A backslash in a back-quoted name, or in a double-quoted one that is
      called or qualifies another (``"x".t``, ``"f"(...)``). ClickHouse decodes
      escapes in both kinds of quoted name and BigQuery in back-quoted ones, so
      `` `sys\\x74em`.users `` reads ``system.users`` while the denylists see
      no such name. A double-quoted value elsewhere (a BigQuery or Databricks
      string such as ``"\\\\d+"``) is data and passes.
    * An unterminated literal: whatever follows it is a matter of opinion (the
      adapter appends text with quotes of its own after the user's SQL).
    * A Unicode-escape identifier (``U&"..."``): it spells a name no pattern
      sees. A ``U&'...'`` string is data and passes.
    * A NUL character, which a C client library reads as the end of the text.

    Prefixes that only change how a literal is DECODED (``N''``, ``B''``,
    ``X''``, ``b''``) end it where a plain literal ends, so they pass. Comments
    are refused by the callers before this runs.

    It also refuses parentheses outside literals that do not balance, so a
    ``)`` cannot close the ``SELECT * FROM (<sql>) AS _src`` the adapters wrap
    a statement in, nor the ``(<filter>)`` a fragment is wrapped in, and put the
    rest of the user's text after the wrapper's window and row cap.
    """
    if "\x00" in sql:
        return "a NUL character: a client library would end the text there"
    heredocs = _clickhouse_heredoc_starts(sql)
    depth = 0
    length = len(sql)
    i = 0
    while i < length:
        char = sql[i]
        if char == "$" and (i in heredocs or _DOLLAR_QUOTE_RE.match(sql, i)):
            return (
                "a dollar-quoted string or ClickHouse heredoc ($$...$$, $tag$...$tag$, "
                f"$1$...$1$): {_DISAGREE} Use a '...' string instead."
            )
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                return f"a ')' without its '(': {_UNBALANCED}"
        if char not in _QUOTE_CHARS:
            i += 1
            continue
        if sql.startswith(char * 3, i):
            return f"three {char} quotes in a row: {_TRIPLE} {_QUOTE_IN_STRING}"
        if char == '"' and sql[max(0, i - 2) : i].lower() == "u&":
            return 'a U&"..." identifier: it spells a name the read-only check cannot read'
        i += 1
        backslash = False
        while True:
            if i >= length:
                return f"an unterminated quoted string or identifier: {_DISAGREE}"
            if sql[i] == "\\":
                end = i
                while end < length and sql[end] == "\\":
                    end += 1
                if (end - i) % 2 and end < length and sql[end] == char:
                    return (
                        f"a {char} escaped with a backslash, or a string that ends in "
                        f"one: {_DISAGREE} {_QUOTE_IN_STRING} {_BACKSLASH_AT_END}"
                    )
                if char == "`":
                    return f"a backslash in a `...` identifier: {_ESCAPED_NAME}"
                backslash = True
                i = end
                continue
            if sql[i] != char:
                i += 1
                continue
            if sql.startswith(char * 3, i):
                return f"three {char} quotes in a row: {_TRIPLE} {_QUOTE_IN_STRING}"
            if sql.startswith(char * 2, i):
                i += 2
                continue
            i += 1
            break
        if char == '"' and backslash and _QUALIFIER_OR_CALL_RE.match(sql, i):
            return f'a backslash in a called or qualifying "..." name: {_ESCAPED_NAME}'
    if depth:
        return f"a '(' without its ')': {_UNBALANCED}"
    return None


def _read_only_select_start(sql: str) -> int | None:
    """Return the top-level SELECT start for a read-only SELECT/CTE statement."""
    leading = sql.lstrip()
    leading_offset = len(sql) - len(leading)
    if _keyword_at(leading, 0, "select"):
        return leading_offset
    if not _keyword_at(leading, 0, "with"):
        return None
    return _find_top_level_keyword(sql, "select", start=leading_offset + len("with"))


def _clause_from_index(sql: str) -> int | None:
    """Index of the FROM *clause* keyword (paren depth 0), or ``None``.

    A ``from`` token nested inside function arguments — ``EXTRACT(EPOCH FROM
    ts)``, ``TRIM(LEADING x FROM col)``, ``SUBSTRING(col FROM n)`` — sits at a
    non-zero parenthesis depth and is therefore *not* the clause boundary. Only
    the first ``from`` at depth 0 separates the projection from the rest of the
    statement. Parentheses inside string literals are not specially handled
    (accepted limitation for v1).
    """
    for match in _FROM_RE.finditer(sql):
        depth = sql.count("(", 0, match.start()) - sql.count(")", 0, match.start())
        if depth == 0:
            return match.start()
    return None


def validate_identifier(name: str) -> str:
    """Validate a raw identifier against the allowlist regex and return it.

    Accepts a plain identifier or a qualified ``schema.table`` dot form
    (``^[a-zA-Z_][a-zA-Z0-9_.]*$``). Rejects whitespace, quotes, semicolons,
    parentheses, comment markers, operators, and a leading digit, so an injection
    attempt never reaches the SQL string. Reuses the module-level identifier
    regex shared with ``validate_measure_column``. Raises ``ValueError`` (English)
    on any violation.
    """
    if not IDENTIFIER_RE.match(name):
        msg = f"Invalid identifier: {name!r}"
        raise ValueError(msg)
    return name


def quote_identifier(name: str, dialect: SqlDialect) -> str:
    """Validate a raw identifier and quote it for ``dialect``.

    Quoting is what makes a RESERVED column name usable: verified against live
    engines, an unquoted ``order`` is a syntax error on PostgreSQL ("syntax error
    at or near \\"order\\"") and on BigQuery ("Unexpected keyword ORDER"), while
    ClickHouse happens to accept it — which is exactly how an unquoted compiler
    ships green and then explodes on two of three warehouses.

    A dot-qualified name is quoted PART BY PART (``"t"."col"`` /  ``\\`t\\`.\\`col\\```),
    never as one blob: all three engines read a single-quoted ``"t.col"`` as one
    weird column name and fail with "Unrecognized name" / "does not exist"
    (verified). Empty parts (``a..b``, ``a.``) are rejected — the identifier regex
    alone would let them through.

    Security: ``validate_identifier`` runs FIRST, and its allowlist regex
    (``^[a-zA-Z_][a-zA-Z0-9_.]*$``) admits neither a backtick nor a double quote,
    so the quote character can never appear inside a part and the quoting can
    never be broken out of.
    """
    validated = validate_identifier(name)
    parts = validated.split(".")
    if any(not part for part in parts):
        msg = f"Invalid identifier: {name!r}"
        raise ValueError(msg)
    quote = _IDENTIFIER_QUOTE[dialect]
    return ".".join(f"{quote}{part}{quote}" for part in parts)


def quote_sql_string_literal(text: str, dialect: SqlDialect) -> str:
    """Quote a plain SQL string literal, escaped the way ``dialect`` demands.

    The escape is NOT shared, and getting it wrong is not cosmetic:

    * **PostgreSQL** doubles the quote (``'o''brien'``). With
      ``standard_conforming_strings`` on (the default), a backslash is a literal
      backslash, so ``'o\\'brien'`` is an *unterminated string* (verified).
    * **BigQuery** has no ``''`` escape at all: ``'o''brien'`` is read as two
      adjacent string literals and dies with "concatenated string literals must be
      separated by whitespace or comments" (verified against ZetaSQL). GoogleSQL
      escapes with a BACKSLASH (``'o\\'brien'``), and a raw newline inside a
      single-quoted literal is an "Unclosed string literal", so newlines are
      escaped too.
    * **ClickHouse** accepts both forms; it is given the backslash form so it
      matches its own adapter's ``_quote_string``.
    * **Databricks** escapes with a backslash, like BigQuery (its parser reads
      ``\\`` escapes in every string literal), so it gets the same form.
    * **Snowflake** reads backslash escapes in single-quoted literals too (and
      accepts ``''``), so it gets the backslash form as well.
    * **Trino** and **Athena** have no escape sequence in a literal at all: a
      backslash is data, so they get PostgreSQL's ``''`` form.

    So the previously-shared ``''`` escaping meant ANY structured filter value
    containing an apostrophe was a hard BigQuery parse error — raised inside a
    worker task, long after the user saved it.

    Escaping order is load-bearing for the backslash dialects: the backslash is
    doubled FIRST, so a value ending in ``\\`` cannot escape the closing quote.
    Injection is not reachable either way — a value can only ever add PAIRED
    quotes, never an odd one (verified: ``x' OR TRUE OR 'y`` compiles to a plain
    string comparison on BigQuery, not a predicate).

    This helper intentionally does not accept arbitrary objects. It is for SQL
    operators that require string-pattern semantics (``LIKE`` / ``contains``),
    where a numeric-looking value must still be represented as a quoted string.
    """
    stripped = text.strip()
    if not stripped:
        raise ValueError("SQL string literal must not be empty")
    if "\x00" in stripped:
        raise ValueError("SQL string literal must not contain NUL bytes")
    if dialect in _STANDARD_STRING_DIALECTS:
        return "'" + stripped.replace("'", "''") + "'"
    escaped = (
        stripped.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n").replace("\r", "\\r")
    )
    return "'" + escaped + "'"


def quote_sql_literal(value: str | int | float | bool, dialect: SqlDialect) -> str:
    """Render one scalar as an injection-safe SQL literal for ``dialect``.

    Numeric and boolean values are emitted as SQL literals (``TRUE``/``FALSE`` is
    accepted by all three engines — verified). String values are trimmed and then
    interpreted as boolean / numeric literals when they match those narrow forms;
    every other string is quoted by :func:`quote_sql_string_literal`, which is
    where the per-dialect escaping lives. This keeps visual condition-builder
    values such as ``3`` usable for ``amount > 3`` while safely quoting free text
    like ``subscription = trial``.
    """
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("SQL numeric literal must be finite")
        return repr(value)

    stripped = value.strip()
    if not stripped:
        raise ValueError("SQL literal string must not be empty")
    if "\x00" in stripped:
        raise ValueError("SQL literal string must not contain NUL bytes")

    lowered = stripped.lower()
    if lowered == "true":
        return "TRUE"
    if lowered == "false":
        return "FALSE"
    if _NUMERIC_LITERAL_RE.fullmatch(stripped):
        return stripped
    return quote_sql_string_literal(stripped, dialect)


def parse_utc_timestamp(text: str) -> datetime | None:
    """Parse a user-entered timestamp into an aware UTC datetime, or ``None``.

    Accepts the ISO-8601 forms a condition builder realistically produces (``T``
    or space separator, optional offset, trailing ``Z``). ``None`` means "this is
    not a timestamp", and the caller falls back to a plain string literal — the
    behavior before this existed — rather than guessing.

    A value with no offset is *assumed UTC*, matching
    :func:`tripl.core.bucketing.to_utc`: the whole point of typing the literal is
    that an offset-less literal would otherwise be re-read in the column's or the
    session's timezone.
    """
    candidate = text.strip()
    if not candidate or not _TIMESTAMP_TEXT_RE.match(candidate):
        return None
    normalized = candidate.replace(" ", "T", 1)
    if normalized.endswith(("Z", "z")):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    return to_utc(parsed)


def quote_timestamp_literal(value: datetime, dialect: SqlDialect, *, kind: TimeKind) -> str:
    """Render a UTC instant as a literal comparable against a ``kind`` time column.

    Mirrors each adapter's own window-bound rendering (ClickHouse ``_utc_literal``,
    PostgreSQL ``_time_window_condition``, BigQuery ``_time_literal``) so a filter
    bound and a window bound cannot disagree about what instant they name.

    A bare ``'2026-01-01 00:00:00'`` string *parses* on all three engines, so this
    is not about syntax — it is about the UTC contract in
    :mod:`tripl.core.bucketing`: an offset-less literal is re-read in the COLUMN's
    timezone (ClickHouse) or the SESSION's (PostgreSQL), which silently shifts the
    comparison. Every form below pins UTC explicitly.

    BigQuery is the one dialect where the literal's *type family* must match the
    column's: ``DATETIME '2026-01-01 00:00:00+00:00'`` is an "Invalid DATETIME
    literal" (verified), because DATETIME is a zone-less wall clock.
    """
    moment = to_utc(value)
    if dialect is SqlDialect.clickhouse:
        return f"parseDateTime64BestEffort('{format_utc_literal(moment)}', 6, 'UTC')"
    if dialect in _TIMESTAMPTZ_DIALECTS:
        return f"TIMESTAMPTZ '{format_utc_literal(moment)}'"
    if dialect is SqlDialect.snowflake:
        # TIMESTAMP_TZ at +00:00 names the instant whatever the column's family:
        # an NTZ column is compared in the session zone, which the adapter pins to
        # UTC, so its wall clock is read as UTC.
        if kind is TimeKind.date:
            return f"TO_DATE('{moment.strftime(_BQ_DATE_LITERAL_FMT)}', 'YYYY-MM-DD')"
        stamp = moment.strftime(_BQ_DATETIME_LITERAL_FMT)
        return f"TO_TIMESTAMP_TZ('{stamp} +00:00', 'YYYY-MM-DD HH24:MI:SS.FF6 TZH:TZM')"
    if dialect in TRINO_DIALECTS:
        # An explicit UTC zone names the instant against either family: a
        # zone-less ``timestamp`` column is compared in the session zone, which
        # is UTC on Athena and which the Trino adapter pins to UTC.
        if kind is TimeKind.date:
            return f"DATE '{moment.strftime(_BQ_DATE_LITERAL_FMT)}'"
        return f"TIMESTAMP '{moment.strftime(_BQ_DATETIME_LITERAL_FMT)} UTC'"
    if dialect is SqlDialect.databricks:
        # A TIMESTAMP_NTZ column classifies as ``timestamp`` and compares against
        # this literal as the same UTC wall clock: the adapter pins the session to UTC.
        if kind is TimeKind.date:
            return f"DATE '{moment.strftime(_BQ_DATE_LITERAL_FMT)}'"
        return f"TIMESTAMP '{format_utc_literal(moment)}'"
    if kind is TimeKind.datetime:
        return f"DATETIME '{moment.strftime(_BQ_DATETIME_LITERAL_FMT)}'"
    if kind is TimeKind.date:
        return f"DATE '{moment.strftime(_BQ_DATE_LITERAL_FMT)}'"
    return f"TIMESTAMP '{format_utc_literal(moment)}'"


def time_kind_of(column: str, column_types: Mapping[str, str] | None) -> TimeKind:
    """Classify a column as a time column using the fact table's stored types.

    ``column_types`` must be ``{name: NATIVE warehouse type}`` — ``native_type``
    from ``FactTable.columns``, falling back to the bucketed ``type`` for rows
    saved before ``native_type`` was captured. It is NOT the bucketed map: fact
    table introspection folds BigQuery ``DATE``, ``DATETIME``, ``TIMESTAMP`` and
    ``TIME`` into the single bucket ``"timestamp"``, so feeding that map here
    collapses every BigQuery time column to :attr:`TimeKind.timestamp` and makes
    the DATE/DATETIME arms of ``quote_timestamp_literal`` unreachable — which is
    a wrong literal type on the one dialect that rejects the mismatch.

    An unknown column — no introspected types at all, or a name that is not in
    them — is :attr:`TimeKind.unsupported`, i.e. "do not type this literal", so
    the compiler falls back to the plain string literal it emitted before.
    """
    if not column_types:
        return TimeKind.unsupported
    type_name = column_types.get(column)
    if type_name is None:
        return TimeKind.unsupported
    return classify_time(type_name)


def lint_dialect_sql(sql: str, dialect: SqlDialect) -> str | None:
    """Actionable message for SQL that cannot run on ``dialect``, else ``None``.

    A PRE-FLIGHT diagnostic, not a security control: it runs *after* the read-only
    gate and can only reject more, never admit more. Its job is to turn "a starter
    query that cannot run on the warehouse you picked" into a sentence the user can
    act on, instead of a driver stack trace.

    It runs in two places: ``services/metric_preview_service`` (the metric
    preview) and the metric save path in ``services/metric_definition_service``,
    which refuses a new or changed ``sql`` SELECT / fact ``filter_sql`` with this
    message. The worker's collection does not call it, so a
    metric stored before the save check existed can still fail in a worker.

    Every rule is a function that provably does NOT resolve on the target dialect,
    checked against live engines so a valid query is never flagged. Rules read the
    text with quoted spans blanked, so a value inside a literal matches nothing.
    In particular:

    * ``DATE_TRUNC(date_expr, part)`` DOES exist on BigQuery, so only the
      ClickHouse/Postgres ``date_trunc('day', ts)`` **string-first** form is flagged.
    * ``countIf`` is NOT flagged on BigQuery: GoogleSQL is case-insensitive, so it
      resolves to the real ``COUNTIF`` (verified).
    """
    code = _mask_quoted_spans(sql)
    for pattern, message in _DIALECT_RULES[dialect]:
        if pattern.search(code):
            return message
    return None


def validate_sql_fragment(text: str) -> str:
    """Validate a raw WHERE-clause fragment (e.g. a metric ``filter_sql``).

    Intended for boolean filter expressions, not full statements. OUTSIDE string
    and quoted-identifier literals, it rejects comment markers
    (``--``/``/*``/``*/``/``#``/``//``), an embedded ``;``, and any forbidden
    DDL/DML/session/``UNION`` keyword plus ``SELECT``/``WITH`` (matched on word
    boundaries, case-insensitively), so a fragment can never embed a correlated
    subquery (``user_id IN (SELECT ...)``) or a CTE. Like the statement gate it
    also refuses a denylisted function call, a literal whose end the warehouses
    disagree on, and unbalanced parentheses (``_literal_bounds_problem``), so the
    fragment cannot close the ``(...)`` it is wrapped in. Returns ``text``
    unchanged.

    "Outside literals" is load-bearing in both directions. Legitimate filters
    pass: ``status IN ('a','b') AND created_at > '2026-01-01'`` (``created_at``
    does not trip ``create``), and so do ``event_name IN ('Delete Account')`` and
    ``utm_campaign = '#launch'``, whose keywords are values a user typed, not SQL.
    Probes are still rejected: ``1=1 UNION SELECT ...``, ``x; DROP ...``, and
    ``x = 'a' UNION SELECT p``, where the keyword sits after a literal that
    closed. Raises ``ValueError`` (English) on violation.
    """
    masked = _mask_quoted_spans(text)
    for marker in _COMMENT_MARKERS:
        if marker in masked:
            msg = f"Filter must not contain comments or comment markers ({marker!r})"
            raise ValueError(msg)
    if ";" in masked:
        msg = "Filter must not contain ';' separators"
        raise ValueError(msg)
    forbidden = _forbidden_code(_code_view(text, masked), _FORBIDDEN_FRAGMENT_RE)
    if forbidden is not None:
        msg = f"Filter must be read-only; disallowed keyword: {forbidden.group(1).upper()}"
        raise ValueError(msg)
    problem = _literal_bounds_problem(text)
    if problem is not None:
        msg = f"Filter must not contain {problem}"
        raise ValueError(msg)
    return text


def coerce_aggregation(agg_fn: MetricAggregation | str) -> MetricAggregation:
    """Constrain an aggregation to the ``MetricAggregation`` DSL.

    Accepts an enum member or its string value and returns the canonical
    ``MetricAggregation``. Raises ``ValueError`` for anything outside the
    DSL (count/sum/avg/min/max/count_distinct).
    """
    if isinstance(agg_fn, MetricAggregation):
        return agg_fn
    try:
        return MetricAggregation(agg_fn)
    except ValueError as exc:
        msg = f"Unsupported aggregation function: {agg_fn!r}"
        raise ValueError(msg) from exc


def validate_measure_column(column: str, allowed_columns: set[str]) -> str:
    """Validate a measure / distinct column against the query allowlist.

    ``allowed_columns`` is the set of column names returned by the adapter's
    ``get_columns`` for the metric's base query. The check mirrors the adapters'
    ``_validate_column``: the name must be a plain identifier and, when the
    allowlist is known (non-empty), must be a member of it. Returns the
    validated raw column name (unescaped) so the caller can quote it with its
    own dialect helper.
    """
    if not IDENTIFIER_RE.match(column):
        msg = f"Invalid measure column: {column!r}"
        raise ValueError(msg)
    if allowed_columns and column not in allowed_columns:
        msg = f"Measure column {column!r} not found in query result"
        raise ValueError(msg)
    return column


def build_aggregate_sql(
    agg_fn: MetricAggregation | str,
    measure_sql: str | None = None,
) -> str:
    """Build a SAFE aggregate SQL fragment from the constrained DSL.

    ``measure_sql`` must be an already-validated, already-escaped identifier
    (e.g. the adapter's quoted column). ``count`` ignores the measure and emits
    ``count(*)``; every other aggregation requires a non-empty ``measure_sql``.
    The returned fragment has no alias; callers append ``AS _value``.

    Output forms (lowercase function names, valid across ClickHouse / Postgres /
    BigQuery): ``count(*)``, ``sum(<m>)``, ``avg(<m>)``, ``min(<m>)``,
    ``max(<m>)``, ``count(DISTINCT <m>)``.
    """
    agg = coerce_aggregation(agg_fn)
    if agg is MetricAggregation.count:
        return "count(*)"
    if not measure_sql:
        msg = f"Aggregation {agg.value!r} requires a measure column"
        raise ValueError(msg)
    if agg is MetricAggregation.count_distinct:
        return f"count(DISTINCT {measure_sql})"
    # sum/avg/min/max map their enum value directly onto the SQL function name.
    return f"{agg.value}({measure_sql})"


def requires_measure(agg_fn: MetricAggregation | str) -> bool:
    """Whether the aggregation needs a measure column (everything but count)."""
    return coerce_aggregation(agg_fn) in _MEASURE_REQUIRED


def validate_select_sql_safety(sql: str) -> str:
    """Structural-safety subset of ``validate_select_sql`` (no column check).

    Used at schema-creation time, before the value/time column names are bound,
    so it asserts only that the statement is a single, read-only ``SELECT``:

    * a single leading ``SELECT`` or top-level ``WITH ... SELECT`` CTE,
    * at most one optional trailing ``;`` and no other ``;`` (no stacked /
      injected second statements),
    * no comment markers (``--``/``#``/``/* */``/``//``),
    * no DDL/DML/session keyword and no ``UNION`` (INSERT/UPDATE/DELETE/DROP/
      ALTER/CREATE/TRUNCATE/GRANT/COPY/UNION/...), and no call to a function
      that leaves the bound source (``_FORBIDDEN_FUNCTION_RE``); a called or
      qualifying quoted name (`` `system`.users ``) counts as the bare name,
    * no literal whose end the warehouses disagree on and no unbalanced
      parentheses (``_literal_bounds_problem``).

    These are checked OUTSIDE string and quoted-identifier literals, so
    ``WHERE event_name != 'System Heartbeat'`` and ``WHERE label = 'Copy of X'``
    are statements about data rather than rejected keywords. A keyword or ``;``
    that a literal closed before is still caught.

    Returns the trimmed statement with any single trailing ``;`` stripped. Raises
    ``ValueError`` (English) on any violation.
    """
    if not sql or not sql.strip():
        msg = "Metric SQL must be a non-empty SELECT statement"
        raise ValueError(msg)

    stripped = sql.strip()
    masked = _mask_quoted_spans(stripped)

    for marker in _COMMENT_MARKERS:
        if marker in masked:
            msg = f"Metric SQL must not contain comments or comment markers ({marker!r})"
            raise ValueError(msg)

    # Allow exactly one optional trailing semicolon; anything else is a stacked
    # statement (or an injected second statement) and is rejected. The trailing
    # `;` is decided on the real text — it is outside any literal by definition,
    # since a statement ending inside one would end with the delimiter instead.
    # `_mask_quoted_spans` preserves length, so the same prefix of the masked copy
    # is what the keyword and `;` scans below must read.
    without_trailing = stripped[:-1].rstrip() if stripped.endswith(";") else stripped
    masked_without_trailing = masked[: len(without_trailing)]
    if ";" in masked_without_trailing:
        msg = "Metric SQL must be a single statement (no ';' separators)"
        raise ValueError(msg)

    if _read_only_select_start(without_trailing) is None:
        msg = "Metric SQL must be a single read-only SELECT statement"
        raise ValueError(msg)

    forbidden = _forbidden_code(
        _code_view(without_trailing, masked_without_trailing), _FORBIDDEN_SQL_RE
    )
    if forbidden is not None:
        msg = f"Metric SQL must be read-only; disallowed keyword: {forbidden.group(1).upper()}"
        raise ValueError(msg)

    problem = _literal_bounds_problem(without_trailing)
    if problem is not None:
        msg = f"Metric SQL must not contain {problem}"
        raise ValueError(msg)

    return without_trailing


def validate_select_sql(metric_sql: str, *, value_column: str, time_column: str) -> str:
    """Validate a user-authored ``sql``-kind SELECT and return it trimmed.

    A valid statement passes ``validate_select_sql_safety`` (single read-only
    ``SELECT`` or ``WITH ... SELECT``, no stacked statements, no comments, no
    DDL/DML/UNION) **and** projects both the value column and the time column.
    The projection is the slice before the FROM *clause*: FROM detection is
    parenthesis-depth-aware, so a ``from`` nested in function arguments
    (``EXTRACT(EPOCH FROM ts)``, ``SUBSTRING(col FROM n)``) is not mistaken for
    the clause boundary.

    Numeric-ness of the value column is enforced downstream at execution time;
    here we only require that both columns are projected. Raises ``ValueError``
    (English) on any violation.
    """
    without_trailing = validate_select_sql_safety(metric_sql)

    select_index = _read_only_select_start(without_trailing)
    if select_index is None:  # Defensive: already checked by validate_select_sql_safety.
        msg = "Metric SQL must be a single read-only SELECT statement"
        raise ValueError(msg)
    select_sql = without_trailing[select_index:]
    from_index = _clause_from_index(select_sql)
    projection = select_sql if from_index is None else select_sql[:from_index]

    for column, label in ((value_column, "value"), (time_column, "time")):
        if not re.search(rf"\b{re.escape(column)}\b", projection, re.IGNORECASE):
            msg = f"Metric SQL must project the {label} column {column!r}"
            raise ValueError(msg)

    return without_trailing


def check_demo_warehouse_sql(sql: str) -> None:
    """Refuse a statement the shared demo warehouse's reader must not run.

    The demo-only denylist (``_DEMO_FORBIDDEN_FUNCTION_RE``) is matched against
    the WHOLE text, string literals included: ``query_to_xml`` runs a query
    given as a literal, and a literal's bounds are exactly what a crafted
    statement makes two scanners disagree on (a quote inside a comment or a
    dollar quote). So ``WHERE event_name = 'set_config'`` is refused too; on
    the demo's own data that costs nothing, and the demo is the only place
    this gate runs. A quoted name is unquoted first (it names the same
    function). Comments, dollar quotes and Unicode-escape identifiers are
    refused outright: each one is a way to make text look like something else;
    so is anything after a ``;`` (a second statement, which the pins do not
    precede), and any statement but a query (``SELECT`` or ``WITH``).
    Raises ``ValueError`` naming what it found.
    """
    text = _QUOTED_PLAIN_NAME_RE.sub(r"\1", sql)
    found = _DEMO_FORBIDDEN_FUNCTION_RE.search(text) or _DEMO_FORBIDDEN_RELATION_RE.search(text)
    if found is not None:
        msg = (
            "The demo warehouse does not allow "
            f"{found.group(1).lower()} anywhere in a query, string literals included: "
            "it is shared by every demo."
        )
        raise ValueError(msg)
    if _UNICODE_IDENTIFIER_RE.search(text):
        msg = 'The demo warehouse does not allow U&"..." identifiers in a query.'
        raise ValueError(msg)
    if _DOLLAR_QUOTE_RE.search(text):
        msg = "The demo warehouse does not allow dollar-quoted strings in a query."
        raise ValueError(msg)
    if any(marker in text for marker in _DEMO_COMMENT_MARKERS):
        msg = "The demo warehouse does not allow comments in a query."
        raise ValueError(msg)
    if _DEMO_SECOND_STATEMENT_RE.search(text):
        msg = "The demo warehouse runs one statement at a time: nothing may follow a ';'."
        raise ValueError(msg)
    if _DEMO_STATEMENT_START_RE.match(text) is None:
        msg = "The demo warehouse runs queries only: a statement must start with SELECT or WITH."
        raise ValueError(msg)
    if _DEMO_MERGE_RE.search(text):
        msg = "The demo warehouse runs queries only: MERGE is not allowed."
        raise ValueError(msg)
