from __future__ import annotations

import itertools
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from tripl.core.adapters.sql_common import IDENTIFIER_RE
from tripl.core.bucketing import format_utc_literal, to_utc
from tripl.core.warehouse_types import TimeKind, classify_time
from tripl.models.domain_enums import MetricAggregation

# Security validator for user-supplied identifiers, filter fragments, and
# SELECT queries, plus dialect-aware literal rendering. Uses identifier
# allowlisting and literal escaping with no bound parameters. The read-only
# gate is dialect-agnostic; ``lint_dialect_sql`` only adds rejections on top.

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

# Word-boundary blocklist for obvious DDL/DML and statement stacking. It is not a
# write barrier: a ``setval`` call or a ``FOR SHARE`` lock clause passes. Do not add
# words like ``for`` or ``share``: ordinary SQL uses them (``SUBSTRING(x FROM 1 FOR
# 3)``). The barrier is the warehouse credential's grants. The PostgreSQL adapter
# also pins ``default_transaction_read_only=on``.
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

# Functions a plain SELECT can use to reach outside the warehouse (Databricks
# external I/O, model calls and JVM reflection, Snowflake Cortex and ``AI_*``) or to
# act on the account (Snowflake ``SYSTEM$``, which can cancel queries). Matched only
# as calls, so a column that shares a name still passes.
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
# Calls that leave the bound source or the read-only contract on one engine. The
# gate does not know the engine, so every source refuses them: add a name only if it
# is not an ordinary function on another engine. PostgreSQL ``*_to_xml``, ``ts_stat``
# and ``ts_rewrite`` run a query passed as a string, which the masked scan cannot
# read. The names from ``url`` to ``merge`` are ClickHouse table functions that reach
# another server, file, storage or database, or run a process (``executable``).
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
# Refuse Databricks ``IDENTIFIER(...)(...)``: the function name sits in a string the
# masker blanks. Any later ``)`` followed by ``(`` counts. Do not match the exact
# closing parenthesis: text after an ambiguous quote stays unmasked, so a ``)`` in a
# literal could end the match early. ``FROM IDENTIFIER('cat.sch.t')`` still passes.
# Callers refuse comments first, so none can sit between ``)`` and ``(``.
_IDENTIFIER_CALL_RE = re.compile(r"\b(identifier)\s*\((?=.*\)\s*\()", re.IGNORECASE | re.DOTALL)
# Unquote plain names that are called or qualify another name (``(`` or ``.``
# follows) so ``_code_view`` exposes `` `ai_query`(...) `` and `` `system`.users ``
# to the denylists without tripping on quoted values like ``"delete"``.
_QUOTED_NAME_SPAN_RE = re.compile(r'([`"])([A-Za-z_][A-Za-z0-9_$]*)\1(?=\s*[.(])')

# Functions refused on the demo warehouse (``DemoPostgresAdapter``). All visitors
# share one reader role, by default on tripl's own PostgreSQL server, so changing
# settings, locking, sleeping, or touching other sessions, server files or the
# write-ahead log affects other visitors and tripl. Names match as whole words,
# inside literals too. The first barrier is the revoked grants in
# ``demo_warehouse.provision.REVOKED_FUNCTION_PATTERNS``.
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
# Reject any text after ``;`` (including inside literals). Simple-query
# execution runs stacked statements without re-sending session pins; a lone
# trailing ``;`` is allowed.
_DEMO_SECOND_STATEMENT_RE = re.compile(r";\s*\S")
# Demo statements must start with ``SELECT`` or ``WITH`` to block ``NOTIFY``,
# ``DO``, ``SET``, ``PREPARE``, ``DECLARE``, and ``LISTEN``. ``_DEMO_MERGE_RE``
# also blocks ``WITH ... MERGE INTO`` (a ``DO NOTHING`` merge writes nothing
# under read-only mode but still acquires a row-exclusive lock).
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


#: Mapping from ``DataSource.db_type`` to dialect. ``synthetic`` keeps ClickHouse
#: for displaying legacy demo SQL even though queries on it are refused.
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


def _fn_re(name: str) -> re.Pattern[str]:
    """A call to ``name(`` — matched case-insensitively (PG and BigQuery both fold)."""
    return re.compile(rf"\b{re.escape(name)}\s*\(", re.IGNORECASE)


#: One rule: what it matches, and its message over the ``_LintEngine`` fields.
_LintRule = tuple[re.Pattern[str], str]

_BUCKET_HINT = "Use {bucket} for a {engine} source."


def _foreign(name: str, owner: str, instead: str = _BUCKET_HINT) -> _LintRule:
    """``name(...)`` belongs to the ``owner`` engine and does not resolve on this one."""
    message = f"{name} is a {owner} function and does not exist on {{engine}}. {instead}"
    return _fn_re(name), message


_TO_START_OF_INTERVAL = _foreign("toStartOfInterval", "ClickHouse")
_COUNT_IF = _foreign("countIf", "ClickHouse", "Use {count_if}.")
_PARSE_BEST_EFFORT = _foreign("parseDateTime64BestEffort", "ClickHouse", "Use a typed {moment}.")
_DATE_BIN = _foreign("date_bin", "PostgreSQL")
_TIMESTAMP_TRUNC = _foreign("TIMESTAMP_TRUNC", "BigQuery")
_TIMESTAMP_BUCKET = _foreign("TIMESTAMP_BUCKET", "BigQuery")
_TIME_SLICE = _foreign("TIME_SLICE", "Snowflake")
#: Greenplum (PostgreSQL 9.4 / 12) and Redshift (PostgreSQL 8.0) predate date_bin.
_DATE_BIN_BEFORE_PG14: _LintRule = (
    _fn_re("date_bin"),
    f"date_bin was added in PostgreSQL 14 and does not exist on {{engine}}. {_BUCKET_HINT}",
)
_BACKTICK: _LintRule = (
    re.compile(r"`"),
    '{engine} does not accept back-quoted identifiers. Use double quotes: "my column".',
)
# `date_trunc(` followed by a STRING first argument. That is the ClickHouse/Postgres
# spelling; GoogleSQL's DATE_TRUNC takes (date_expr, date_part) and answers this form
# with "A valid date part name is required but found <column>" (verified on ZetaSQL).
_DATE_TRUNC_STRING_FIRST: _LintRule = (
    re.compile(r"\bdate_trunc\s*\(\s*['\"]", re.IGNORECASE),
    "BigQuery (GoogleSQL) has no date_trunc('<part>', <timestamp>): its DATE_TRUNC "
    f"takes (date_expr, date_part), not a leading string. {_BUCKET_HINT}",
)
#: ``count(*) FILTER (WHERE ...)``, which Redshift (PostgreSQL 8.0) never gained.
_FILTER_CLAUSE: _LintRule = (
    re.compile(r"\)\s*filter\s*\(\s*where\b", re.IGNORECASE),
    "{engine} has no aggregate FILTER (WHERE ...) clause. Fold the condition "
    "into the aggregate instead: {count_if}.",
)


@dataclass(frozen=True)
class _LintEngine:
    """What one engine lacks, and how its messages spell what to write instead."""

    engine: str
    bucket: str
    #: Every rule verified to fail on this engine, first match first.
    lacks: tuple[_LintRule, ...]
    count_if: str = ""
    moment: str = ""

    def rules(self) -> tuple[_LintRule, ...]:
        return tuple((pattern, message.format(**vars(self))) for pattern, message in self.lacks)


#: Listed per engine, never inferred: PostgreSQL 14 has date_bin, countIf resolves on
#: BigQuery, and a missing rule may only mean that nobody checked it on a live engine.
_POSTGRES_BEFORE_14 = (
    _DATE_BIN_BEFORE_PG14,
    _TIMESTAMP_TRUNC,
    _TO_START_OF_INTERVAL,
    _COUNT_IF,
    _PARSE_BEST_EFFORT,
    _BACKTICK,
)
#: Verified on Trino 483; Athena runs Trino SQL.
_TRINO = _LintEngine(
    engine="Trino",
    bucket="date_trunc('day', <time column>)",
    count_if="count_if(<condition>)",
    moment="literal such as TIMESTAMP '2026-01-01 00:00:00 UTC'",
    lacks=(
        _TO_START_OF_INTERVAL,
        _DATE_BIN,
        _TIMESTAMP_TRUNC,
        _TIMESTAMP_BUCKET,
        _TIME_SLICE,
        _COUNT_IF,
        _PARSE_BEST_EFFORT,
        _BACKTICK,
    ),
)
_LINT_ENGINES: dict[SqlDialect, _LintEngine] = {
    SqlDialect.bigquery: _LintEngine(
        engine="BigQuery",
        bucket="TIMESTAMP_TRUNC(<time column>, DAY, 'UTC')",
        moment="literal such as TIMESTAMP '2026-01-01 00:00:00+00:00'",
        lacks=(_DATE_TRUNC_STRING_FIRST, _TO_START_OF_INTERVAL, _DATE_BIN, _PARSE_BEST_EFFORT),
    ),
    SqlDialect.databricks: _LintEngine(
        engine="Databricks",
        bucket="date_trunc('DAY', <time column>)",
        count_if="count_if(<condition>)",
        moment="literal such as TIMESTAMP '2026-01-01 00:00:00+00:00'",
        lacks=(
            _TO_START_OF_INTERVAL,
            _DATE_BIN,
            _TIMESTAMP_TRUNC,
            _TIMESTAMP_BUCKET,
            _COUNT_IF,
            _PARSE_BEST_EFFORT,
        ),
    ),
    SqlDialect.snowflake: _LintEngine(
        engine="Snowflake",
        bucket="DATE_TRUNC('DAY', <time column>) or TIME_SLICE(<time column>, 1, 'DAY')",
        count_if="COUNT_IF(<condition>)",
        moment="value such as '2026-01-01 00:00:00 +00:00'::TIMESTAMP_TZ",
        lacks=(
            _TO_START_OF_INTERVAL,
            _DATE_BIN,
            _TIMESTAMP_TRUNC,
            _TIMESTAMP_BUCKET,
            _COUNT_IF,
            _PARSE_BEST_EFFORT,
            _BACKTICK,
        ),
    ),
    SqlDialect.postgres: _LintEngine(
        engine="PostgreSQL",
        bucket="date_bin(INTERVAL '1 day', <time column>, TIMESTAMPTZ '1970-01-01 00:00:00+00:00')",
        count_if="count(*) FILTER (WHERE <condition>)",
        moment="literal such as TIMESTAMPTZ '2026-01-01 00:00:00+00:00'",
        lacks=(
            _TIMESTAMP_TRUNC,
            _TIMESTAMP_BUCKET,
            _TO_START_OF_INTERVAL,
            _COUNT_IF,
            _PARSE_BEST_EFFORT,
            _BACKTICK,
        ),
    ),
    SqlDialect.greenplum: _LintEngine(
        engine="Greenplum",
        bucket="date_trunc('day', <time column>)",
        count_if="count(*) FILTER (WHERE <condition>)",
        moment="literal such as TIMESTAMPTZ '2026-01-01 00:00:00+00:00'",
        lacks=_POSTGRES_BEFORE_14,
    ),
    SqlDialect.redshift: _LintEngine(
        engine="Redshift",
        bucket="date_trunc('day', <time column>)",
        count_if="count(CASE WHEN <condition> THEN 1 END)",
        moment="literal such as TIMESTAMPTZ '2026-01-01 00:00:00+00:00'",
        lacks=(*_POSTGRES_BEFORE_14, _FILTER_CLAUSE),
    ),
    SqlDialect.trino: _TRINO,
    SqlDialect.athena: replace(_TRINO, engine="Athena"),
    SqlDialect.clickhouse: _LintEngine(
        engine="ClickHouse",
        bucket="toStartOfInterval(<time column>, INTERVAL 1 DAY, 'UTC')",
        lacks=(_TIMESTAMP_TRUNC, _TIMESTAMP_BUCKET, _DATE_BIN),
    ),
}

#: Per-dialect "this cannot run here" rules, each verified against a live engine so a
#: valid query is never flagged. The first match is the message.
_DIALECT_RULES = {dialect: engine.rules() for dialect, engine in _LINT_ENGINES.items()}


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
    """Return the offsets of each ``$`` that ClickHouse parses as a heredoc opening.

    ClickHouse takes any text between two consecutive ``$`` as a tag (``$1$``,
    ``$x y$``) and opens a heredoc when the same tag occurs again later. Count the
    ``$`` inside string literals too: ClickHouse's search for the closing tag does
    not skip them. Callers ask only about a ``$`` outside a literal.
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
    """Replace the interior of closed quoted spans with spaces, preserving length.

    Prevents string data like ``'Delete Account'`` or ``'#launch'`` from tripping
    keyword, semicolon, or comment scans, while keeping character offsets aligned
    with ``sql`` for slicing trailing semicolons.

    Stops masking and scans the remainder raw whenever literal boundaries become
    dialect-dependent: unterminated quotes, a delimiter after an odd run of
    backslashes (escaping vs standard-conforming engines), triple quotes
    (BigQuery), and dollar quotes or ClickHouse heredocs. Doubled delimiters
    stay safe because both single-literal and adjacent-literal readings treat
    the masked interior as data. ``_literal_bounds_problem`` later rejects all
    such ambiguous constructs outright.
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
    """Return ``masked`` with called or qualifying quoted plain names unquoted.

    Exposes `` `ai_query`(...) `` and `` `system`.users `` to denylists while
    leaving string literals masked. Pads unquoted names with spaces so adjacent
    tokens still match ``\\b`` (offsets no longer align with ``sql``).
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
    """Return a reason if engines disagree on literal bounds or parens are unbalanced.

    Refuses: NUL bytes; unquoted dollar quotes and ClickHouse heredocs;
    unterminated literals; runs of 3+ quotes (BigQuery triple quotes); a quote
    after an odd run of backslashes (escaping vs standard-conforming engines);
    backslashes inside back-quoted names or called/qualifying double-quoted
    names (ClickHouse/BigQuery escape decoding); ``U&"..."`` Unicode identifiers;
    and unbalanced parentheses outside literals, which could close the adapter's
    ``FROM (<sql>)`` or ``(<filter>)`` wrapper early. Callers must reject comments first.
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
    """Return the index of the first ``FROM`` keyword at parenthesis depth 0, or ``None``.

    Skips ``FROM`` inside calls like ``EXTRACT(EPOCH FROM ts)`` or
    ``SUBSTRING(col FROM n)``. Known limit: parentheses inside string literals are
    counted too, so an unpaired one (``':)'``) can hide the clause.
    """
    for match in _FROM_RE.finditer(sql):
        depth = sql.count("(", 0, match.start()) - sql.count(")", 0, match.start())
        if depth == 0:
            return match.start()
    return None


def validate_identifier(name: str) -> str:
    """Validate a plain or dot-qualified identifier against ``IDENTIFIER_RE``.

    Rejects whitespace, quotes, semicolons, parentheses, comment markers,
    operators, and leading digits; raises ``ValueError`` on failure.
    """
    if not IDENTIFIER_RE.match(name):
        msg = f"Invalid identifier: {name!r}"
        raise ValueError(msg)
    return name


def quote_identifier(name: str, dialect: SqlDialect) -> str:
    """Validate a raw identifier and quote each dot-separated part for ``dialect``.

    Quoting makes reserved names like ``order`` usable. Each part is quoted on its
    own, because ``"t.col"`` would name one column. Parts are not escaped: this is
    safe only while ``IDENTIFIER_RE`` admits no quote character. Rejects empty
    parts such as ``a..b`` or ``a.``.
    """
    validated = validate_identifier(name)
    parts = validated.split(".")
    if any(not part for part in parts):
        msg = f"Invalid identifier: {name!r}"
        raise ValueError(msg)
    quote = _IDENTIFIER_QUOTE[dialect]
    return ".".join(f"{quote}{part}{quote}" for part in parts)


def quote_sql_string_literal(text: str, dialect: SqlDialect) -> str:
    """Quote a non-empty string literal using ``dialect``'s escaping rules.

    PostgreSQL, Greenplum, Trino and Athena read a backslash as data, so a quote is
    doubled. The others get backslash escapes: BigQuery rejects ``''`` and a raw
    newline. Escape the backslash first, or a value could escape the closing quote.
    ``memory_sql._BACKSLASH_ESCAPES`` must decode every sequence emitted here.
    Strips whitespace and rejects empty strings and NUL bytes.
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
    """Render a scalar as an injection-safe SQL literal for ``dialect``.

    Strings are trimmed first. One that reads as a boolean or a number (``"true"``,
    ``"3"``) is emitted unquoted, so a condition-builder value works in
    ``amount > 3``. Any other string goes to :func:`quote_sql_string_literal`, which
    always quotes. Rejects empty strings, NUL bytes and non-finite floats.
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
    """Parse an ISO-8601 timestamp string into an aware UTC datetime, or ``None``.

    Assumes UTC when no offset is present (matching ``bucketing.to_utc``).
    Returns ``None`` for non-timestamp strings so callers fall back to plain
    string literals.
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
    """Render a UTC instant as a typed literal comparable against ``kind`` on ``dialect``.

    Must name the same instant as the adapter's ``_time_literal``, though the literal
    type may differ for zone-less columns. A literal that can carry a zone states UTC,
    because a bare string is read in the column's or session's timezone. On BigQuery
    the literal type must match ``kind``: ``DATETIME`` rejects an offset.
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
    """Classify ``column``'s time family from native warehouse column types.

    ``column_types`` maps names to native warehouse types. Pass the bucketed type only
    where no native one is stored: the bucketed ``"timestamp"`` hides BigQuery ``DATE``
    and ``DATETIME``, which then get a literal type BigQuery rejects. An unknown column
    is ``TimeKind.unsupported``: the caller must not type its literal as a time.
    """
    if not column_types:
        return TimeKind.unsupported
    type_name = column_types.get(column)
    if type_name is None:
        return TimeKind.unsupported
    return classify_time(type_name)


def lint_dialect_sql(sql: str, dialect: SqlDialect) -> str | None:
    """Return an actionable message when ``sql`` uses constructs invalid on ``dialect``.

    Pre-flight check run in ``metric_preview_service`` and
    ``metric_definition_service`` after the read-only gate (not in workers).
    Scans masked SQL so string data never triggers rules.
    """
    code = _mask_quoted_spans(sql)
    for pattern, message in _DIALECT_RULES[dialect]:
        if pattern.search(code):
            return message
    return None


def validate_sql_fragment(text: str) -> str:
    """Validate a raw WHERE-clause boolean fragment and return it unchanged.

    Outside quoted spans, rejects comments, semicolons, DDL/DML and ``UNION``
    keywords, and denylisted calls. It also rejects ``SELECT`` and ``WITH``, so a
    filter cannot embed a subquery or a CTE. ``_literal_bounds_problem`` keeps the
    fragment from closing the ``(...)`` it is wrapped in.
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
    """Validate a measure column against ``IDENTIFIER_RE`` and ``allowed_columns``.

    When ``allowed_columns`` is non-empty, requires membership. Returns the
    unescaped column name for dialect-specific quoting by the caller.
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
    """Build an aggregate SQL expression from an allowlisted ``MetricAggregation``.

    ``measure_sql`` must already be validated and quoted (ignored for ``count``).
    Returns unaliased standard SQL (``count(*)``, ``sum(...)``, ``avg(...)``,
    ``min(...)``, ``max(...)``, ``count(DISTINCT ...)``).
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
    """Validate that ``sql`` is a single read-only ``SELECT`` or ``WITH ... SELECT``.

    Outside quoted spans, rejects comments, non-trailing semicolons, forbidden
    keywords, and denylisted calls (including quoted call/qualifier names), then
    runs ``_literal_bounds_problem``. Strips any single trailing semicolon.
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
    """Validate a ``sql``-kind metric query and verify it projects value and time columns.

    Applies ``validate_select_sql_safety`` and checks both column names appear
    before the top-level ``FROM`` clause (ignoring ``FROM`` inside calls).
    Numeric-ness of the value column is checked at execution time.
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
    """Refuse statements disallowed on the shared demo PostgreSQL warehouse.

    Scans the whole text for forbidden names. Do not mask literals here: a crafted
    statement can make the scanner and PostgreSQL disagree on where one ends.
    Double-quoted plain names are unquoted first, since they name the same function.
    Also refuses ``U&"..."``, dollar quotes, comments, text after a ``;``,
    ``MERGE INTO`` and any statement that is not a query.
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
