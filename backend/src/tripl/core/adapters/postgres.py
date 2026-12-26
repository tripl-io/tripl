from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NoReturn, override

import psycopg
from psycopg import sql as pg_sql

from tripl.core.adapters.base import (
    ColumnInfo,
    FieldContractExpectation,
    contract_bound_literal,
)
from tripl.core.adapters.dialect_sql_adapter import (
    DialectSqlAdapter,
    LiteralBinder,
    ValueBinder,
)
from tripl.core.adapters.errors import WarehouseCapabilityError
from tripl.core.adapters.measure_validator import build_aggregate_sql
from tripl.core.adapters.sql_common import SCHEMA_ROW_LIMIT, json_path_parts, truncate_sql
from tripl.core.bucketing import EPOCH, WEEK_ORIGIN, bucket_origin, format_utc_literal
from tripl.core.intervals import IntervalUnit, get_interval
from tripl.core.json_string_columns import JSON_STRING_UNSUPPORTED
from tripl.core.warehouse_types import TimeKind, classify_time
from tripl.json_paths import split_property_field
from tripl.models.domain_enums import MetricAggregation

logger = logging.getLogger(__name__)

# System schemas that hold Postgres internals, not user data. They are excluded
# from catalog introspection so autocomplete only surfaces queryable user tables.
_SYSTEM_SCHEMAS = ("pg_catalog", "information_schema")

# date_bin() — which every PostgreSQL bucket expression depends on — was added in
# PostgreSQL 14. libpq reports the server version as MMmmmm (140005 == 14.5), so
# this is the integer floor of a supported server. The dialect subclasses that
# bucket without date_bin (``greenplum``, ``redshift``) set their own floor.
_MIN_SERVER_VERSION = 140000


def _is_local_host(host: str) -> bool:
    return host in {"localhost", "127.0.0.1", "::1", ""}


def _format_server_version(version: int) -> str:
    """Render libpq's packed server version (140005) as a human "14.5"."""
    return f"{version // 10000}.{version % 10000}"


# --- connection settings -----------------------------------------------------

#: The connection parameters this adapter understands. Anything else is REJECTED
#: rather than swallowed by ``**kwargs``: a typo'd or inapplicable option that is
#: silently dropped looks configured but isn't, which for a TLS option means the
#: operator believes the link is encrypted when it is not.
_SUPPORTED_PARAMS = (
    "hostaddr",
    "timeout_seconds",
    "sslmode",
    "sslrootcert",
    "sslcert",
    "sslkey",
    "search_path",
)

#: libpq's TLS modes, weakest first. A closed allowlist: an unrecognized value is
#: rejected, never passed through to libpq (which would fall back to its own
#: default) and never dropped (which would silently downgrade the connection).
_SSL_MODES = ("disable", "allow", "prefer", "require", "verify-ca", "verify-full")

#: Modes that check the server certificate against a CA, and so need one.
_SSL_VERIFYING_MODES = frozenset({"verify-ca", "verify-full"})

#: Default TLS mode when unpinned. Remote hosts default to ``require`` rather
#: than libpq's ``prefer`` (which silently falls back to plaintext); operators
#: wanting plaintext must opt in explicitly. Localhost keeps ``prefer`` because
#: local dev servers typically lack certificates.
_DEFAULT_REMOTE_SSLMODE = "require"
_DEFAULT_LOCAL_SSLMODE = "prefer"

#: We are handed certificate/key PEM *content* (it lives in an encrypted DB column),
#: while libpq only takes filesystem paths. Anything without a PEM header is a
#: mistake worth shouting about — most likely a path, which we must not silently
#: treat as a certificate.
_PEM_HEADER = "-----BEGIN"

#: libpq's key-file permission check: a private key readable by group or other is
#: REFUSED outright ("private key file has group or world access"). The temp dir is
#: 0700 and every file in it 0600, so the check passes and the key is never exposed
#: to another user on the host.
_TLS_DIR_MODE = 0o700
_TLS_FILE_MODE = 0o600


@dataclass(frozen=True)
class _TlsFiles:
    """Materialized TLS material: a private temp dir and the libpq paths into it."""

    directory: str | None
    paths: dict[str, str]


def _resolve_sslmode(host: str, sslmode: str | None) -> str:
    if sslmode is None:
        return _DEFAULT_LOCAL_SSLMODE if _is_local_host(host) else _DEFAULT_REMOTE_SSLMODE
    if sslmode not in _SSL_MODES:
        msg = f"Unsupported sslmode: {sslmode!r}. Supported modes are: {', '.join(_SSL_MODES)}."
        raise WarehouseCapabilityError(msg)
    return sslmode


def _tls_pem_material(
    *,
    sslmode: str,
    sslrootcert: str | None,
    sslcert: str | None,
    sslkey: str | None,
) -> dict[str, str]:
    """Validate TLS inputs and return PEM strings to materialize by libpq name.

    Rejects certificate material with ``sslmode=disable``, verifying modes
    without ``sslrootcert``, and half of an ``sslcert``/``sslkey`` pair so
    inapplicable options fail loudly instead of being ignored.
    """
    pems = {"sslrootcert": sslrootcert, "sslcert": sslcert, "sslkey": sslkey}
    provided = {name: pem for name, pem in pems.items() if pem}

    if sslmode == "disable" and provided:
        msg = (
            f"sslmode=disable never negotiates TLS, so {', '.join(sorted(provided))} "
            "cannot be applied. Remove the certificate material or raise sslmode."
        )
        raise WarehouseCapabilityError(msg)
    if sslmode in _SSL_VERIFYING_MODES and not sslrootcert:
        msg = f"sslmode={sslmode} verifies the server certificate but no sslrootcert was given."
        raise WarehouseCapabilityError(msg)
    if bool(sslcert) != bool(sslkey):
        msg = "Client certificate authentication needs both sslcert and sslkey, not one of them."
        raise WarehouseCapabilityError(msg)
    for name, pem in provided.items():
        if _PEM_HEADER not in pem:
            # Never echo the value: sslkey is a private key.
            msg = f"{name} must be PEM content (a '{_PEM_HEADER}...' block), not a file path."
            raise WarehouseCapabilityError(msg)
    return provided


def _materialize_tls_files(pems: dict[str, str]) -> _TlsFiles:
    """Write each PEM entry to a 0600 temp file inside a 0700 directory for libpq.

    Sets permissions explicitly via ``os.chmod`` so the process umask cannot
    weaken them. Callers must clean up on close and on failed connect.
    """
    if not pems:
        return _TlsFiles(None, {})
    directory = tempfile.mkdtemp(prefix="tripl-pg-tls-")
    os.chmod(directory, _TLS_DIR_MODE)
    paths: dict[str, str] = {}
    try:
        for name, pem in pems.items():
            path = os.path.join(directory, f"{name}.pem")
            handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _TLS_FILE_MODE)
            with os.fdopen(handle, "w") as file:
                file.write(pem if pem.endswith("\n") else pem + "\n")
            os.chmod(path, _TLS_FILE_MODE)
            paths[name] = path
    except OSError:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    return _TlsFiles(directory, paths)


#: Single schema identifier for ``search_path``. Must match
#: ``core.adapters.settings._SEARCH_PATH_RE``: allows ``$`` after the first
#: character, rejects ``$user``, and uses ``\Z`` to disallow trailing newlines.
_SEARCH_PATH_PART_RE = re.compile(r"\A[a-zA-Z_][a-zA-Z0-9_$]*\Z")


def _validated_search_path(search_path: str) -> str:
    """Validate ``search_path`` as a comma-separated list of bare identifiers.

    Interpolated into libpq startup ``options`` (cannot be bound), so rejecting
    quoting, ``$user``, and whitespace prevents SQL injection and option splitting.
    """
    parts = [part.strip() for part in search_path.split(",")]
    if not parts or any(not part for part in parts):
        msg = f"Invalid search_path: {search_path!r}"
        raise WarehouseCapabilityError(msg)
    invalid = [part for part in parts if not _SEARCH_PATH_PART_RE.match(part)]
    if invalid:
        msg = (
            f"Invalid search_path schema name(s): {', '.join(repr(part) for part in invalid)}. "
            "search_path takes a comma-separated list of plain identifiers."
        )
        raise WarehouseCapabilityError(msg)
    return ",".join(parts)


# --- session pins ------------------------------------------------------------


def set_statements(settings: Sequence[tuple[str, str]]) -> str:
    """The settings as one ``SET name TO value; ...`` text (bare-token values only)."""
    return "; ".join(f"SET {name} TO {value}" for name, value in settings)


def _bypass(method: str) -> psycopg.NotSupportedError:
    return psycopg.NotSupportedError(
        f"the warehouse adapter runs statements through execute() only: {method} would "
        "skip the session pins (and checks) it sends before every statement"
    )


class RefusingServerCursor(psycopg.ServerCursor[Any]):
    """A named cursor's statements would skip the pins and checks."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise _bypass("a server-side cursor")


def rearming_cursor(
    pins: str, check: Callable[[str], None] | None = None
) -> type[psycopg.Cursor[Any]]:
    """Return a cursor class that re-applies ``pins`` before every ``execute``.

    A plain ``SELECT set_config(...)`` can alter session settings mid-connection,
    so re-sending ``pins`` keeps changes from outliving one statement. Refuses
    ``executemany``, ``stream``, and ``copy`` so no path bypasses ``pins`` or ``check``.
    """

    class RearmingCursor(psycopg.Cursor[Any]):
        """Runs the session pins, then the statement, on every ``execute``."""

        def executemany(self, *args: Any, **kwargs: Any) -> NoReturn:
            raise _bypass("executemany()")

        def stream(self, *args: Any, **kwargs: Any) -> NoReturn:
            raise _bypass("stream()")

        def copy(self, *args: Any, **kwargs: Any) -> NoReturn:
            raise _bypass("copy()")

        def execute(
            self,
            query: Any,
            params: Any = None,
            *,
            prepare: bool | None = None,
            binary: bool | None = None,
        ) -> RearmingCursor:
            if check is not None:
                text = (
                    query.as_string(self.connection)
                    if isinstance(query, pg_sql.Composable)
                    else query
                )
                check(text.decode() if isinstance(text, bytes) else str(text))
            # Never prepared: the pins are several statements, which only the
            # simple query protocol runs (psycopg would prepare a string it
            # has seen five times, and a prepared statement holds one).
            super().execute(pins, prepare=False)
            super().execute(query, params, prepare=prepare, binary=binary)
            return self

    return RearmingCursor


# --- field contracts ---------------------------------------------------------

#: Guards ``::numeric`` in range contracts so malformed or huge values yield
#: NULL (BAD) instead of raising. Caps integer runs at 510 digits, fraction runs
#: at 1275 digits, and exponents at 4 digits (covering all float64 values inside
#: PostgreSQL's ``numeric`` limits). Built from fixed 255-digit blocks plus one
#: tail because POSIX ARE caps ``{m,n}`` at 255 and adjacent variable blocks
#: backtrack exponentially in Python tests.
_INTEGER_DIGITS = "([0-9]{255})?[0-9]{1,255}"
_FRACTION_DIGITS = "([0-9]{255}){0,4}[0-9]{0,255}"
_LEADING_FRACTION_DIGITS = "([0-9]{255}){0,4}[0-9]{1,255}"
_FINITE_NUMBER_RE = (
    rf"^[+-]?({_INTEGER_DIGITS}(\.{_FRACTION_DIGITS})?|\.{_LEADING_FRACTION_DIGITS})"
    r"([eE][+-]?[0-9]{1,4})?$"
)

#: Case-insensitive spellings of non-finite floats. Handled outside ``::numeric``
#: because PostgreSQL sorts NaN above every number, whereas Python and ClickHouse
#: evaluate every NaN comparison as false.
_POSITIVE_INF_RE = r"^[+]?inf(inity)?$"
_NEGATIVE_INF_RE = r"^[-]inf(inity)?$"
_NAN_RE = r"^[+-]?nan$"


def _jsonb_object(value_sql: str) -> str:
    """Cast a json/jsonb expression to a jsonb object, or ``{}`` for NULL/non-objects.

    Collapsing NULL, scalars, and arrays to ``{}`` ensures path walks yield no
    rows instead of raising or returning NULL.
    """
    return (
        f"CASE WHEN jsonb_typeof({value_sql}::jsonb) = 'object' "
        f"THEN {value_sql}::jsonb ELSE '{{}}'::jsonb END"
    )


#: Recursive descent over a jsonb document, emitting one row per *leaf*: a dotted
#: path and the jsonb value at it. Only objects are recursed into, so an array or a
#: JSON ``null`` is a leaf at its own path. ClickHouse differs on ``null``:
#: ``JSONAllPaths`` never reports a key whose only value is null.
#: The caller supplies the seed relation as ``{seed}`` (any relation with a single
#: jsonb-object column ``_doc``).
_JSON_LEAF_WALK = (
    "_walk(_path, _value) AS ("
    "SELECT _kv.key, _kv.value FROM {seed} AS _seed, LATERAL jsonb_each(_seed._doc) AS _kv "
    "UNION ALL "
    "SELECT _walk._path || '.' || _kv.key, _kv.value "
    "FROM _walk, LATERAL jsonb_each(_walk._value) AS _kv "
    "WHERE jsonb_typeof(_walk._value) = 'object'"
    ")"
)


def epoch_bucket_expression(time_sql: str, interval_code: str) -> str:
    """Implement ``floor_to_bucket`` via epoch arithmetic for servers without ``date_bin``.

    Bins from ``EPOCH`` (or ``WEEK_ORIGIN`` for weeks) using ``floor`` so times
    before the origin align properly. Relies on the pinned UTC session timezone
    so naive and aware columns share one grid.
    """
    spec = get_interval(interval_code)
    origin = bucket_origin(interval_code)
    width = int(spec.delta.total_seconds())
    origin_seconds = int(origin.timestamp())
    offset = f"date_part('epoch', {time_sql}) - {origin_seconds}"
    return (
        f"(TIMESTAMPTZ '{format_utc_literal(origin)}' + "
        f"CAST(floor(({offset}) / {width}) * {width} AS BIGINT) * INTERVAL '1 second')"
    )


class PostgresAdapter(DialectSqlAdapter):
    """PostgreSQL warehouse adapter (requires PostgreSQL 14+ for ``date_bin``).

    Pins UTC session timezone and uses explicit-offset ``TIMESTAMPTZ`` bounds.
    Scan shape grouping uses top-level keys (``jsonb_object_keys``); nested
    leaf discovery uses ``_JSON_LEAF_WALK``. Range contracts cast via a
    regex-guarded ``::numeric`` check.

    Regex contracts use POSIX ARE (``~``), which differs from the other engines:
    * ``\\b`` is a backspace, not a word boundary (``\\y``). The pattern compiles, so
      it is not skipped, but it matches no ordinary text and every row is bad.
    * ``$`` matches only at the end. Python also matches before a trailing newline.
    * Python named groups (``(?P<name>...)``) are rejected by ARE and skipped
      per expectation via ``_probe_contract_regex`` (see ``BaseAdapter``).
    * Lookaround and backreferences work here and in Python, but RE2 rejects them.
    """

    #: Set only when TLS material had to be written to disk. A class-level default
    #: keeps ``close()`` safe on an adapter built with ``object.__new__`` (the unit
    #: tests do that to exercise SQL generation without a server).
    _tls_dir: str | None = None

    # --- dialect seams -------------------------------------------------------
    # Greenplum and Redshift speak this wire protocol and most of this SQL; what
    # differs is collected here and in the methods marked "dialect seam", so a
    # subclass overrides a named difference instead of copying a query.

    #: The engine's name in user-facing errors.
    engine_label = "PostgreSQL"
    _ROW_NUMBER = "ROW_NUMBER"
    _NESTED_INLINE = True
    supports_json_string_columns = False
    #: libpq's packed ``server_version`` floor, checked by ``test_connection``.
    min_server_version = _MIN_SERVER_VERSION
    #: Why ``min_server_version`` is the floor, and what to upgrade to, for the
    #: refusal message.
    min_server_version_reason = "every time-bucket query uses date_bin(), which was added in"
    min_server_upgrade_target = "14"
    #: Schemas never offered for autocomplete.
    system_schemas: tuple[str, ...] = _SYSTEM_SCHEMAS
    #: The unbounded text type every value is rendered as for comparison.
    text_type = "text"
    #: The domain a range contract compares in, and the guard a value must match
    #: before it is cast there (see ``_contract_bad_condition``).
    contract_number_type = "numeric"
    contract_number_re = _FINITE_NUMBER_RE
    #: Whether the session settings go in libpq's startup ``options``; when not,
    #: they are applied with ``SET`` right after the connection opens.
    session_settings_at_startup = True

    def __init__(
        self,
        host: str,
        port: int,
        database: str,
        username: str = "",
        password: str = "",
        timeout_seconds: int | None = None,
        sslmode: str | None = None,
        sslrootcert: str | None = None,
        sslcert: str | None = None,
        sslkey: str | None = None,
        search_path: str | None = None,
        hostaddr: str | None = None,
        **kwargs: object,
    ) -> None:
        # An unknown connection parameter is a hard error, not something **kwargs
        # quietly eats. The alternative — accepting `sslmod=verify-full` and
        # connecting in plaintext anyway — is the failure mode this guard exists
        # to prevent ("rejected, not ignored").
        if kwargs:
            unknown = ", ".join(sorted(kwargs))
            msg = (
                f"Unsupported PostgreSQL connection parameter(s): {unknown}. "
                f"Supported: {', '.join(_SUPPORTED_PARAMS)}."
            )
            raise ValueError(msg)

        # Pinned on connect and sent again before every statement.
        # timezone: a column without an offset is compared and bucketed in the
        # session timezone, so a non-UTC session would shift windows and buckets.
        # standard_conforming_strings: doubling the quote is a safe escape only
        # when this is on. Otherwise a backslash can close a literal early.
        # default_transaction_read_only: defence in depth only, since SQL can turn
        # it off. The write barrier is the database role.
        # statement_timeout: the server cancels runaway queries.
        connect_timeout = timeout_seconds if timeout_seconds and timeout_seconds > 0 else None
        session_settings = self._session_settings(connect_timeout, search_path)
        options = (
            " ".join(f"-c {name}={value}" for name, value in session_settings)
            if self.session_settings_at_startup
            else None
        )

        mode = _resolve_sslmode(host, sslmode)
        tls = _materialize_tls_files(
            _tls_pem_material(
                sslmode=mode,
                sslrootcert=sslrootcert,
                sslcert=sslcert,
                sslkey=sslkey,
            )
        )
        self._tls_dir = tls.directory

        try:
            self._conn = psycopg.connect(
                host=host,
                # A vetted address (hosted): libpq connects here and still
                # verifies TLS against ``host``. None is dropped from the conninfo.
                hostaddr=hostaddr,
                port=port,
                dbname=database,
                user=username or "postgres",
                password=password or "",
                autocommit=True,
                connect_timeout=connect_timeout,
                # None (settings applied below instead) is dropped from the conninfo.
                options=options,
                sslmode=mode,
                # libpq reads the certificate material from disk; a None is dropped
                # from the conninfo rather than sent as an empty path.
                sslrootcert=tls.paths.get("sslrootcert"),
                sslcert=tls.paths.get("sslcert"),
                sslkey=tls.paths.get("sslkey"),
            )
            if not self.session_settings_at_startup:
                try:
                    with self._conn.cursor() as cur:
                        for name, value in session_settings:
                            cur.execute(f"SET {name} TO {value}")
                except BaseException:
                    # An open session missing a pin must not be kept either.
                    self._conn.close()
                    raise
        except BaseException:
            # A refused connection must not leave a private key on disk.
            self._remove_tls_files()
            raise
        self._conn.cursor_factory = rearming_cursor(set_statements(session_settings))
        self._conn.server_cursor_factory = RefusingServerCursor
        self._allowed_columns: set[str] = set()
        self._type_names: dict[int, str] = {}

    def server_name(self, server_version: int) -> str:
        """How the refusal message names the server: ``PostgreSQL 13.23``."""
        return f"{self.engine_label} {_format_server_version(server_version)}"

    def _session_settings(
        self, statement_timeout_seconds: int | None, search_path: str | None
    ) -> list[tuple[str, str]]:
        """Dialect seam: the session settings pinned before the first query.

        Each value is a bare token — the validated search path included — so it
        is safe both in the space-separated startup ``options`` and after ``SET``.
        See ``__init__`` for why each one is pinned.
        """
        settings = [
            ("timezone", "UTC"),
            ("standard_conforming_strings", "on"),
            ("default_transaction_read_only", "on"),
        ]
        if statement_timeout_seconds is not None:
            settings.append(("statement_timeout", str(statement_timeout_seconds * 1000)))
        if search_path is not None:
            # Validated to a bare identifier list, so it can neither inject SQL nor
            # smuggle whitespace into the space-separated options string.
            settings.append(("search_path", _validated_search_path(search_path)))
        return settings

    def _remove_tls_files(self) -> None:
        if self._tls_dir is None:
            return
        shutil.rmtree(self._tls_dir, ignore_errors=True)
        self._tls_dir = None

    def close(self) -> None:
        try:
            self._conn.close()
        finally:
            # The certificate and key files exist only for this connection's
            # lifetime; the key in particular must not be left behind.
            self._remove_tls_files()

    def test_connection(self) -> bool:
        """Probe the server and reject versions below ``min_server_version``.

        Reads ``server_version`` from the libpq handshake (no extra round trip)
        so unsupported servers fail upfront instead of later on missing SQL
        functions such as ``date_bin``.
        """
        server_version = self._conn.info.server_version
        if server_version < self.min_server_version:
            minimum = _format_server_version(self.min_server_version).removesuffix(".0")
            msg = (
                f"{self.server_name(server_version)} is too old for tripl: "
                f"{self.min_server_version_reason} PostgreSQL {minimum}. "
                f"Upgrade the server to {self.min_server_upgrade_target} or newer."
            )
            raise WarehouseCapabilityError(msg)
        with self._conn.cursor() as cur:
            cur.execute("SELECT 1")
            row = cur.fetchone()
            return bool(row and row[0] == 1)

    def _run(
        self, sql: str, params: ValueBinder | None = None, *, timeout_cap: float | None = None
    ) -> tuple[list[str], list[tuple[object, ...]]]:
        """Execute one statement; the server cancels it at the session's ``statement_timeout``.

        ``params`` carries nothing to send: every value is already a literal in
        ``sql``. No statement of this family has a ``timeout_cap``.
        """
        del params, timeout_cap
        with self._conn.cursor() as cur:
            cur.execute(sql)
            names = [str(column.name) for column in cur.description or []]
            return names, [tuple(row) for row in cur.fetchall()]

    def _type_name(self, oid: int) -> str:
        """Resolve a Postgres type OID, appending ``[]`` for array OIDs.

        psycopg returns the element's ``TypeInfo`` for an array OID too, so without
        the ``array_oid`` check ``jsonb[]`` would be read as ``jsonb``. Do not use
        ``format_type()``: it renames scalars (``int4`` to ``integer``), changing the
        stored ``observed_type`` and ``native_type`` of unchanged columns.
        """
        cached = self._type_names.get(oid)
        if cached is not None:
            return cached
        info = self._conn.adapters.types.get(oid)
        if info is None:
            name = f"oid_{oid}"
        elif oid == info.array_oid:
            name = f"{info.name}[]"
        else:
            name = info.name
        self._type_names[oid] = name
        return name

    def get_columns(self, base_query: str) -> list[ColumnInfo]:
        with self._conn.cursor() as cur:
            cur.execute(f"SELECT * FROM ({base_query}) AS _src LIMIT 0")
            columns: list[ColumnInfo] = []
            for desc in cur.description or []:
                type_name = self._type_name(desc.type_code)
                # Postgres cursor descriptions don't expose nullability — be
                # conservative and assume nullable; the analyzer side rechecks.
                columns.append(ColumnInfo(name=desc.name, type_name=type_name, is_nullable=True))
        return self._remember_columns(base_query, columns)

    def _schema_rows(self) -> list[tuple[object, ...]]:
        # Introspect every non-system schema, not just the search_path: on real
        # Postgres the user's tables often live in a schema outside the connection
        # search_path, or they reference `schema.table` across schemas.
        # `table_schema = current_schema()` is computed server-side so the
        # "bare vs qualified" decision tracks the connection's default schema
        # (the first existing entry of search_path, typically `public`).
        sql = self._schema_columns_sql()
        logger.debug("PG schema introspection query: %s", truncate_sql(sql))
        _, rows = self._run(sql)
        return rows

    def _schema_columns_sql(self) -> str:
        """Dialect seam: one row per user column, ``(schema, table, column, type,
        is_current_schema)``, ordered by schema, table and position."""
        excluded = ", ".join(self._quote_string(name) for name in self.system_schemas)
        return (
            "SELECT table_schema, table_name, column_name, data_type, "
            "(table_schema = current_schema()) AS is_current_schema "
            "FROM information_schema.columns "
            f"WHERE table_schema NOT IN ({excluded}) "
            f"ORDER BY table_schema, table_name, ordinal_position LIMIT {SCHEMA_ROW_LIMIT}"
        )

    def _bucket_expression(self, time_column: str, interval_code: str) -> str:
        """Dialect seam: translate an interval code into PostgreSQL bucket SQL.

        Must match ``tripl.core.bucketing.floor_to_bucket``. Uses ``EPOCH`` for
        sub-week intervals and ``WEEK_ORIGIN`` (Monday) for weeks, with explicit
        ``+00:00`` origins so non-UTC sessions cannot shift the grid. A column without
        an offset still needs the pinned UTC session (see ``__init__``).
        """
        spec = get_interval(interval_code)
        col = self._quote_ident(self._validate_column(time_column))
        if spec.unit is IntervalUnit.week:
            origin = format_utc_literal(WEEK_ORIGIN)
            return f"date_bin(INTERVAL '{7 * spec.count} days', {col}, TIMESTAMPTZ '{origin}')"
        origin = format_utc_literal(EPOCH)
        return (
            f"date_bin(INTERVAL '{spec.count} {spec.unit.value}s', {col}, TIMESTAMPTZ '{origin}')"
        )

    def _json_path_expression(self, column: str, path: str) -> str:
        steps = "".join(f" -> '{part}'" for part in json_path_parts(path))
        return f"({self._quote_ident(self._validate_column(column))}{steps})::text"

    def _json_object_or_null(self, quoted: str) -> str:
        raise WarehouseCapabilityError(JSON_STRING_UNSUPPORTED)

    def _string_value_expression(self, column: str) -> str:
        quoted = self._quote_ident(self._validate_column(column))
        return f"COALESCE({self._cast_text(quoted)}, '')"

    def _property_value_expression(self, column: str, path: str) -> str:
        """Extract one JSON path of a ``json``/``jsonb`` column as nullable text.

        Uses ``#>>`` (works on both ``json`` and ``jsonb``) returning unquoted
        scalars, JSON text for nested values, and SQL NULL for missing paths or
        JSON null.
        """
        quoted = self._quote_ident(self._validate_column(column))
        path_array = ", ".join(self._quote_string(part) for part in json_path_parts(path))
        return f"({quoted} #>> ARRAY[{path_array}]::text[])"

    def _field_value_expression(self, field: str) -> str:
        """``_string_value_expression`` for a scalar column or a property entry."""
        if split_property_field(field) is None:
            return self._string_value_expression(field)
        return f"COALESCE({self._field_operand(field)}, '')"

    def _new_params(self) -> LiteralBinder:
        return LiteralBinder(self._quote_string)

    def _quote_ident(self, name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    def _cast_text(self, expr: str) -> str:
        return f"{expr}::{self.text_type}"

    def _quote_string(self, value: str) -> str:
        """Dialect seam: a string literal. Doubling the quote is the whole escape
        only because ``standard_conforming_strings`` is pinned on (``__init__``)."""
        return "'" + value.replace("'", "''") + "'"

    @override
    def _count_where(self, condition: str) -> str:
        return f"count(*) FILTER (WHERE {condition})"

    @override
    def _aggregate_where(
        self, aggregation: MetricAggregation, measure_sql: str, condition: str
    ) -> str:
        return f"{build_aggregate_sql(aggregation, measure_sql)} FILTER (WHERE {condition})"

    @override
    def _byte_ordered(self, expression: str) -> str:
        # A text sort follows the database collation, so the same tie would break one
        # way under C and another under en_US.UTF-8. "C" ships with every server.
        return f'{expression} COLLATE "C"'

    @override
    def _time_kind(self, time_column: str) -> TimeKind:
        return classify_time(self._column_types.get(time_column, ""))

    def _time_literal(self, time_column: str, value: datetime) -> str:
        """A ``TIMESTAMPTZ`` literal with an explicit ``+00:00``, for a column of any type.

        An offset-less literal is read in the *session* timezone. A naive column
        is promoted to timestamptz for the comparison in that same timezone,
        which ``__init__`` pins to UTC, so naive and aware columns agree.
        """
        del time_column
        return f"TIMESTAMPTZ '{format_utc_literal(value)}'"

    def _json_paths_expression(self, column: str) -> str:
        """Return sorted ``text[]`` of top-level keys for one row's JSON document.

        Uses top-level keys instead of recursive ``jsonb_each`` (too expensive per
        row across full scan windows; nested discovery lives in
        ``get_json_path_samples``). NULL, scalars, and arrays yield ``ARRAY[]::text[]``.
        """
        c = self._quote_ident(self._validate_column(column))
        return (
            "(SELECT COALESCE(array_agg(_key ORDER BY _key), ARRAY[]::text[]) "
            f"FROM jsonb_object_keys({_jsonb_object(c)}) AS _key)"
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
        """Discover nested JSON paths and JSON-text samples server-side.

        Bounded by ``sample_row_limit``, ``path_limit``, and ``sample_limit``.
        Unaddressable paths are logged and skipped. ``include_objects`` keeps
        non-empty object nodes (see ``BaseAdapter``).
        """
        if not json_columns or path_limit <= 0 or sample_limit <= 0 or sample_row_limit <= 0:
            return {column: {} for column in json_columns}

        where_clause = self._time_window_where_clause(time_column, time_from, time_to)
        samples_by_column: dict[str, dict[str, list[object]]] = {}
        # An empty object has no key to type, so it is no sample of one.
        node_filter = (
            "_value <> '{}'::jsonb" if include_objects else "jsonb_typeof(_value) <> 'object'"
        )

        for column in json_columns:
            c = self._validate_column(column)
            seed = (
                f"(SELECT {_jsonb_object(self._quote_ident(c))} AS _doc "
                f"FROM ({base_query}) AS _src{where_clause} LIMIT {int(sample_row_limit)})"
            )
            # A JSON null renders as the text 'null'; it is ordered last so it only
            # occupies a sample slot for a path that has nothing else to show.
            sql = (
                f"WITH RECURSIVE {_JSON_LEAF_WALK.format(seed=seed)}, "
                "_leaf AS ("
                "SELECT DISTINCT _path, _value::text AS _text FROM _walk "
                f"WHERE {node_filter}"
                "), _ranked AS ("
                "SELECT _path, _text, "
                "DENSE_RANK() OVER (ORDER BY _path) AS _prank, "
                "ROW_NUMBER() OVER (PARTITION BY _path ORDER BY (_text = 'null'), _text) AS _vrank "
                "FROM _leaf"
                ") "
                "SELECT _path, _text FROM _ranked "
                f"WHERE _prank <= {int(path_limit)} AND _vrank <= {int(sample_limit)} "
                "ORDER BY _path, _vrank"
            )
            logger.debug("PG JSON path discovery query: %s", truncate_sql(sql))
            _, rows = self._run(sql)

            column_samples: dict[str, list[object]] = {}
            for raw_path, raw_text in rows:
                path = str(raw_path)
                try:
                    self._json_path_expression(c, path)
                except ValueError:
                    logger.info("Skipping unsupported JSON path %s.%s", c, path)
                    continue
                # The path is registered even when its only value is a JSON null,
                # so a null-valued key is still discoverable (with no samples).
                samples = column_samples.setdefault(path, [])
                if raw_text is None or raw_text == "null":
                    continue
                samples.append(raw_text)
            samples_by_column[c] = column_samples

        return samples_by_column

    @override
    def _probe_contract_regex(self, pattern: str) -> None:
        """Compile ``pattern`` as POSIX ARE with a table-less query.

        Safe mid-scan only because the connection runs in autocommit mode (a
        refused pattern cannot abort a surrounding transaction). Quotes with
        ``_quote_string`` under pinned ``standard_conforming_strings=on``.
        """
        self._run(f"SELECT '' ~ {self._quote_string(pattern)}")

    def _contract_text(self, field: str) -> str:
        return f"COALESCE({self._cast_text(self._field_operand(field))}, '')"

    def _regex_mismatch(self, value: str, pattern: str) -> str:
        # An unanchored POSIX match. ARE is not Python `re`: see the class docstring.
        return f"NOT ({value} ~ {pattern})"

    @override
    def _contract_sample(self, value: str | None, bad: str) -> str:
        source = self._cast_text("'<NULL>'") if value is None else value
        return self._aggregate_where(MetricAggregation.min, source, bad)

    def _out_of_range(self, value: str, expectation: FieldContractExpectation) -> str:
        """The range test in ``contract_number_type``, never casting what it cannot hold."""
        # A bare cast on 'twelve' RAISES and takes every contract in the statement
        # with it, so only what already looks like a number small enough to hold is
        # cast (see _FINITE_NUMBER_RE). `numeric` rather than float8, whose input
        # function also raises on overflow and on underflow to zero. What comparing
        # exact decimals costs near a bound is declared in the field contract section
        # of BaseAdapter and in warehouse-parity.md.
        number_type = self.contract_number_type
        bounds: list[str] = []
        # The cast on a bound states the comparison domain: `numeric >= double
        # precision` would resolve to float8.
        if expectation.min_value is not None:
            bounds.append(f">= {contract_bound_literal(expectation.min_value)}::{number_type}")
        if expectation.max_value is not None:
            bounds.append(f"<= {contract_bound_literal(expectation.max_value)}::{number_type}")
        finite_in_range = " AND ".join(f"{value}::{number_type} {bound}" for bound in bounds)
        # An infinity is never cast: +inf is above every (finite) max and meets
        # every min, -inf the reverse. Casting it would need 'Infinity' in the
        # numeric domain, which only PostgreSQL 14+ has.
        positive_inf_in_range = "TRUE" if expectation.max_value is None else "FALSE"
        negative_inf_in_range = "TRUE" if expectation.min_value is None else "FALSE"
        in_range = (
            f"CASE WHEN {value} ~ {self._quote_string(self.contract_number_re)} "
            f"THEN {finite_in_range} "
            f"WHEN {value} ~* {self._quote_string(_POSITIVE_INF_RE)} "
            f"THEN {positive_inf_in_range} "
            f"WHEN {value} ~* {self._quote_string(_NEGATIVE_INF_RE)} "
            f"THEN {negative_inf_in_range} "
            "END"
        )
        # COALESCE(..., TRUE) turns "did not parse" (NULL) into BAD. NaN is excluded
        # first: Postgres sorts it above every number, while Python makes every NaN
        # comparison false.
        return (
            f"NOT ({value} ~* {self._quote_string(_NAN_RE)}) AND COALESCE(NOT ({in_range}), TRUE)"
        )
