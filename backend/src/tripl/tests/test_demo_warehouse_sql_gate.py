"""The demo warehouse's SQL denylist (``check_demo_warehouse_sql``).

``DemoPostgresAdapter`` runs it on every statement before sending it; the
PostgreSQL side (revoked functions, re-armed settings) is covered by
``test_demo_warehouse_pg``.
"""

from __future__ import annotations

import pytest

from tripl.core.adapters.measure_validator import check_demo_warehouse_sql


@pytest.mark.parametrize(
    ("statement", "named"),
    [
        ("SELECT set_config('statement_timeout', '0', false)", "set_config"),
        ("select PG_SLEEP (1)", "pg_sleep"),
        ("SELECT pg_sleep_for('1 minute')", "pg_sleep_for"),
        ("SELECT pg_try_advisory_xact_lock(1)", "pg_try_advisory_xact_lock"),
        ("SELECT pg_advisory_lock(1, 2)", "pg_advisory_lock"),
        ("SELECT pg_cancel_backend(42)", "pg_cancel_backend"),
        ("SELECT pg_terminate_backend(42)", "pg_terminate_backend"),
        ("SELECT * FROM pg_stat_activity", "pg_stat_activity"),
        ("SELECT pg_stat_get_activity(NULL)", "pg_stat_get_activity"),
        ("SELECT pg_stat_get_backend_pid(1)", "pg_stat_get_backend_pid"),
        # Other sessions' statistics, progress and locks.
        ("SELECT pg_stat_get_db_numbackends(1)", "pg_stat_get_db_numbackends"),
        ("SELECT * FROM pg_locks", "pg_locks"),
        ("SELECT * FROM pg_lock_status()", "pg_lock_status"),
        ("SELECT pg_blocking_pids(42)", "pg_blocking_pids"),
        ("SELECT pg_safe_snapshot_blocking_pids(42)", "pg_safe_snapshot_blocking_pids"),
        ("SELECT lo_get(16384)", "lo_get"),
        ("SELECT pg_read_file('/etc/passwd')", "pg_read_file"),
        ("SELECT pg_ls_dir('.')", "pg_ls_dir"),
        ("SELECT pg_notify('c', 'x')", "pg_notify"),
        # Writes to the WAL from a read-only transaction.
        ("SELECT pg_logical_emit_message(false, 'p', 'x')", "pg_logical_emit_message"),
        # Whether another session waits on a lock (pg_blocking_pids' sibling).
        (
            "SELECT pg_isolation_test_session_is_blocked(1, '{2}')",
            "pg_isolation_test_session_is_blocked",
        ),
        # A quoted name names the same function, qualified or not.
        ('SELECT "pg_sleep"(1)', "pg_sleep"),
        ("SELECT pg_catalog.\"set_config\"('work_mem', '2GB', false)", "set_config"),
        # A comment between the name and its parenthesis is still a call.
        ("SELECT pg_sleep/* x */(1)", "pg_sleep"),
        ("SELECT pg_sleep -- x\n(1)", "pg_sleep"),
        # Functions that run a query given as text.
        ("SELECT query_to_xml('select 1', true, true, '')", "query_to_xml"),
        (
            "SELECT query_to_xml_and_xmlschema('select 1', true, true, '')",
            "query_to_xml_and_xmlschema",
        ),
        ("SELECT cursor_to_xml('c', 1, true, true, '')", "cursor_to_xml"),
        ("SELECT table_to_xmlschema('events', true, true, '')", "table_to_xmlschema"),
        ("SELECT schema_to_xml('public', true, true, '')", "schema_to_xml"),
        ("SELECT database_to_xml(true, true, '')", "database_to_xml"),
        ("SELECT * FROM ts_stat('select 1')", "ts_stat"),
        ("SELECT ts_rewrite('a'::tsquery, 'select 1')", "ts_rewrite"),
        # A name inside a literal is refused too: query_to_xml would run it, and
        # the probes below make a literal's bounds a matter of opinion.
        (
            "SELECT query_to_xml('select pg_terminate_backend(pid) from pg_stat_activity', "
            "true, true, '')",
            "query_to_xml",
        ),
        ("SELECT count(*) FROM events WHERE event_name = 'set_config(x)'", "set_config"),
        ("SELECT count(*) FROM events WHERE screen_name = 'pg_stat_activity'", "pg_stat_activity"),
        # A quote inside a comment or a dollar quote opens no literal for
        # PostgreSQL, but it does for a scanner that skips literals.
        ("SELECT 1 /* ' */, pg_terminate_backend(123) -- '", "pg_terminate_backend"),
        ("SELECT 1 -- '\n, pg_terminate_backend(123) -- '", "pg_terminate_backend"),
        ("SELECT $$'$$, pg_cancel_backend(1), $$'$$", "pg_cancel_backend"),
        ("SELECT $a$'$a$ AS x, set_config('statement_timeout','0',false), $a$'$a$", "set_config"),
    ],
)
def test_a_session_reaching_call_is_refused(statement: str, named: str) -> None:
    with pytest.raises(ValueError, match=f"does not allow {named} anywhere in a query"):
        check_demo_warehouse_sql(statement)


@pytest.mark.parametrize(
    ("statement", "refused"),
    [
        ('SELECT U&"\\0070g_sleep"(1)', "identifiers"),
        ("SELECT $$x$$", "dollar-quoted"),
        ("SELECT $body$x$body$ AS b", "dollar-quoted"),
        ("SELECT 1 -- note", "comments"),
        ("SELECT 1 /* note */", "comments"),
        ("SELECT 1 */", "comments"),
        # A second statement would run after the pins, not behind them.
        ("SELECT 1; SET statement_timeout = 0", "one statement at a time"),
        ("SELECT 1 ;RESET ALL", "one statement at a time"),
        # An escape string's backslash-quote is no end of the literal to
        # PostgreSQL, whatever a scanner that reads it as one decides.
        ("SELECT E'\\'' AS a; SET work_mem = '4GB'", "one statement at a time"),
        ("SELECT count(*) FROM events WHERE event_name = 'a;b'", "one statement at a time"),
        ("SELECT 1 /* /* nested */ */", "comments"),
        ("SELECT 1 /* unterminated", "comments"),
    ],
)
def test_text_that_hides_text_is_refused(statement: str, refused: str) -> None:
    with pytest.raises(ValueError, match=refused):
        check_demo_warehouse_sql(statement)


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT count(*) FROM events",
        "SELECT current_setting('statement_timeout')",
        # Ordinary literals, and one ``$`` (a regex anchor) is not a dollar quote.
        "SELECT count(*) FROM events WHERE event_name = 'Purchase Completed'",
        "SELECT count(*) FROM events WHERE amount ~ '^[0-9]+$' AND x - 1 > 0",
        # Longer names that merely contain a denylisted one.
        "SELECT my_set_config, set_configs FROM t",
        'SELECT "event_name" FROM "events"',
        "SELECT U&'d\\0061ta'",
        # A trailing ``;`` ends the one statement.
        "SELECT count(*) FROM events;",
        "SELECT count(*) FROM events ;\n  ",
        # Queries in their other shapes.
        "  (SELECT count(*) FROM events)",
        "with e AS (SELECT * FROM events) SELECT count(*) FROM e",
        "SELECT * FROM (VALUES (1), (2)) AS v(x)",
        "SELECT * FROM events e, LATERAL (SELECT e.amount) AS l",
    ],
)
def test_ordinary_sql_passes(statement: str) -> None:
    check_demo_warehouse_sql(statement)


@pytest.mark.parametrize(
    "statement",
    [
        # Each one reaches other sessions or leaves state on the shared
        # connection, and no privilege refuses it: NOTIFY needs no pg_notify,
        # DO builds names out of pieces, SET / PREPARE / DECLARE outlive the
        # statement.
        "NOTIFY chan, 'x'",
        "LISTEN chan",
        "UNLISTEN *",
        "DO 'begin end'",
        "SET statement_timeout = 0",
        "RESET ALL",
        "PREPARE p AS SELECT 1",
        "EXECUTE p",
        "DEALLOCATE ALL",
        "DECLARE c CURSOR WITH HOLD FOR SELECT 1",
        "COPY (SELECT 1) TO STDOUT",
        "CALL p()",
        "LOCK TABLE events IN ACCESS SHARE MODE",
        "BEGIN",
        "SHOW work_mem",
        "EXPLAIN ANALYZE SELECT 1",
        "VALUES (1)",
        "TABLE events",
        "select_x",
    ],
)
def test_a_statement_that_is_not_a_query_is_refused(statement: str) -> None:
    with pytest.raises(ValueError, match="runs queries only"):
        check_demo_warehouse_sql(statement)


@pytest.mark.parametrize(
    ("statement", "refused"),
    [
        # Every way to name a refused function: qualified, spaced, quoted,
        # upper case, in FROM, behind LATERAL or a CTE, cast from a literal.
        ("SELECT pg_catalog . pg_sleep (1)", "pg_sleep"),
        ('SELECT "PG_SLEEP"(1)', "pg_sleep"),
        ("SELECT * FROM pg_sleep(1)", "pg_sleep"),
        ("SELECT * FROM events, LATERAL pg_sleep(1) AS s", "pg_sleep"),
        ("WITH RECURSIVE r AS (SELECT pg_sleep(1)) SELECT * FROM r", "pg_sleep"),
        ("SELECT * FROM (VALUES (set_config('a', 'b', false))) AS v", "set_config"),
        ("SELECT 'pg_sleep'::regproc", "pg_sleep"),
        ("SELECT 'pg_sleep(double precision)'::regprocedure::oid", "pg_sleep"),
        ("SELECT 'pg_stat_activity'::regclass", "pg_stat_activity"),
        ("SELECT x.pg_sleep(1) FROM events AS x", "pg_sleep"),
        ("TABLE pg_locks", "pg_locks"),
        # An escape string's \' keeps the literal open, so the ';' is inside
        # it for PostgreSQL; refused all the same.
        ("SELECT E'\\';' AS a", "one statement"),
        # A MERGE whose branches all DO NOTHING writes nothing, so the
        # read-only transaction lets it hold its row-exclusive lock.
        (
            "WITH x AS (SELECT 1 AS id) MERGE INTO events e USING x ON e.id = x.id "
            "WHEN MATCHED THEN DO NOTHING WHEN NOT MATCHED THEN DO NOTHING",
            "MERGE",
        ),
        (
            "WITH m AS (MERGE INTO events e USING (SELECT 1 AS id) x ON e.id = x.id "
            "WHEN MATCHED THEN DO NOTHING RETURNING 1) SELECT count(*) FROM m",
            "MERGE",
        ),
    ],
)
def test_bypass_attempts_the_gate_refuses(statement: str, refused: str) -> None:
    with pytest.raises(ValueError, match=refused):
        check_demo_warehouse_sql(statement)


@pytest.mark.parametrize(
    "statement",
    [
        # Passed by the gate, refused by the server: the read-only transaction
        # (row locks, a writable CTE, SELECT INTO) or the reader's grants (a
        # superuser-only setting). test_demo_warehouse_pg runs these seven on
        # a server; the cases below them are checked by hand only.
        "SELECT * FROM events FOR UPDATE",
        "SELECT * FROM events FOR NO KEY UPDATE",
        "SELECT * FROM events FOR SHARE",
        "SELECT * FROM events FOR KEY SHARE",
        "WITH d AS (DELETE FROM events RETURNING *) SELECT count(*) FROM d",
        "SELECT 1 INTO mine",
        "SELECT current_setting('data_directory')",
        # Bounded by the statement timeout and temp_file_limit.
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r) SELECT count(*) FROM r",
        "SELECT count(*) FROM generate_series(1, 1000000000)",
        # A string spelling a refused name by escapes is only text: every
        # function that would run text as a query is refused by name.
        "SELECT E'pg\\x5fsleep(1)'",
        "SELECT U&'pg\\005fsleep(1)'",
        # PostgreSQL 15+ refuses a name glued to a number (trailing junk).
        "SELECT 1pg_sleep(1)",
    ],
)
def test_what_the_gate_leaves_to_the_server(statement: str) -> None:
    check_demo_warehouse_sql(statement)
