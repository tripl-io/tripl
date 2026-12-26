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

#: Default when the data source does not pin a mode. A remote host gets ``require``,
#: not libpq's ``prefer``: ``prefer`` negotiates TLS if the server offers it and
#: silently falls back to PLAINTEXT if it doesn't, so it guarantees nothing and a
#: stripped connection is indistinguishable from a healthy one. ``require`` fails
#: loudly instead; an operator whose server genuinely has no TLS can still ask for
#: ``prefer``/``disable`` explicitly, which is a decision on the record rather than
#: a default nobody chose. localhost keeps ``prefer`` — dev and docker Postgres
#: usually have no certificate at all, and the traffic never leaves the machine.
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
    """Validate the TLS inputs and return the PEMs to materialize, by libpq name.

    Rejects the combinations libpq would either ignore or die on much later:
    certificate material handed to a connection that will never negotiate TLS, a
    verifying mode with no CA to verify against, and half of a client-certificate
    pair. All three are "inapplicable parameters", and silently accepting any of
    them means the connection is not what the configuration says it is.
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
    """Write PEM content to a private 0600 temp file per entry, for libpq to read.

    The directory is created 0700 and the files 0600 *explicitly* (``os.open``'s
    mode is masked by the process umask, so it is not on its own a guarantee).
    Callers own the cleanup: :meth:`PostgresAdapter.close` removes the directory,
    and a failed connect removes it too, so a private key never outlives the
    connection it was created for.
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


#: A schema name in a ``search_path``. Deliberately the same shape as
#: ``core.adapters.settings._SEARCH_PATH_RE``, which validates the value on the way IN:
#: a legal Postgres identifier may contain ``$`` after the first character, and the
#: two layers must accept exactly the same set or a config the API took would be
#: rejected at connect time. A leading ``$`` is still out, so ``$user`` cannot slip
#: through either. ``\Z`` rather than ``$``, which also matches before a trailing
#: newline.
_SEARCH_PATH_PART_RE = re.compile(r"\A[a-zA-Z_][a-zA-Z0-9_$]*\Z")


def _validated_search_path(search_path: str) -> str:
    """Check a ``search_path`` is a plain identifier list before it is interpolated.

    ``search_path`` is a list of *identifiers*, not a literal, so it cannot be bound
    as a parameter and has to be interpolated into the libpq startup options — which
    makes it an injection vector unless it is checked. Only bare identifiers are
    allowed (no quoting, no ``$user``, no whitespace), which is also what keeps the
    space-separated ``options`` string unambiguous.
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
    """A cursor class that sends ``pins``, then the statement, on every ``execute``.

    A statement can change its own session's settings without a ``SET``:
    ``SELECT set_config('statement_timeout', '0', false)`` is a plain query.
    Settings pinned once on connect would then hold only until the first such
    statement, and every statement after it on this connection (ours included,
    whose string literals rely on ``standard_conforming_strings``) would run
    without them. Sent before every statement, a setting changed inside one
    statement cannot outlive it.

    ``check``, when given, sees the statement text first and raises to refuse
    it. The pins and the check happen in ``execute`` only, so every other way
    psycopg sends a statement (``executemany``, ``stream``, ``copy``) raises
    instead: a method added to an adapter later that used one would otherwise
    skip both without anything noticing.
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

#: A decimal or scientific-notation number of BOUNDED magnitude, and nothing else.
#: Guards the ``::numeric`` cast in the range-contract SQL: Postgres RAISES on a bad
#: cast rather than yielding NULL the way ClickHouse's ``toFloat64OrNull`` does, and
#: one malformed value in one row would abort the whole contract query. The CASE only
#: casts what already matched, so a malformed value falls out as NULL — i.e. as BAD.
#:
#: The bounds on the digit runs are the other half of the guard, not tidiness.
#: Syntax alone is not enough: ``1e999999999`` is a perfectly well-formed number
#: that no Postgres numeric type can hold, so an unbounded pattern still let the
#: cast raise. ``numeric`` holds at most 131072 digits before and 16383 after the
#: decimal point. POSIX ARE bounds (``{m,n}``) only accept counts from 0 to 255, so
#: a wider run is spelled as consecutive runs of at most 255 each.
#:
#: The widths are those of the float8 domain the OTHER engines parse in, which is
#: what this guard is standing in for: a double prints with at
#: most 309 integer digits (``1.8e308``) and at most 1074 fractional places (the
#: smallest subnormal, ``5e-324``, written out in full). So the integer run takes
#: up to 510 digits and the fractional run up to 1275. A single 255-digit cap,
#: as this used to be, turned a 256-digit number — which Python's ``float`` and
#: ClickHouse's ``toFloat64OrNull`` both parse — into BAD on PostgreSQL alone.
#: With the four-digit exponent that caps
#: what reaches the cast at 10^10509 with at most 11274 fractional places, inside
#: both ``numeric`` limits.
#:
#: Residual, by design: a literal with more digits than that, or a five-digit
#: exponent, matches no arm of the CASE, stays NULL and is reported BAD by the
#: ``COALESCE(NOT (...), TRUE)`` below. That is the verdict the guard already gives
#: ``'twelve'``, and it never raises — which is the property that matters here.
#:
#: Spelled as up to N exact 255-digit blocks and then one ``{m,255}`` tail rather
#: than as N adjacent ``{0,255}`` runs: the adjacent form is ambiguous about where
#: one run ends, which costs PostgreSQL's DFA nothing but sends a backtracking
#: engine (Python's ``re``, which the tests match it with) exponential on a long
#: non-matching input.
_INTEGER_DIGITS = "([0-9]{255})?[0-9]{1,255}"
_FRACTION_DIGITS = "([0-9]{255}){0,4}[0-9]{0,255}"
_LEADING_FRACTION_DIGITS = "([0-9]{255}){0,4}[0-9]{1,255}"
_FINITE_NUMBER_RE = (
    rf"^[+-]?({_INTEGER_DIGITS}(\.{_FRACTION_DIGITS})?|\.{_LEADING_FRACTION_DIGITS})"
    r"([eE][+-]?[0-9]{1,4})?$"
)

#: The non-finite spellings ``float()`` and ``toFloat64OrNull`` both accept, matched
#: case-insensitively (``~*``). They are handled apart from the cast because
#: PostgreSQL orders NaN as GREATER THAN every other number (this is true of
#: ``numeric`` exactly as it was of ``double precision``), while Python and
#: ClickHouse make every NaN comparison false — so a NaN routed through the cast
#: would report as "above max" on Postgres and as "in range" everywhere else.
#: Keeping NaN out of the comparison entirely is what makes the three agree.
_POSITIVE_INF_RE = r"^[+]?inf(inity)?$"
_NEGATIVE_INF_RE = r"^[-]inf(inity)?$"
_NAN_RE = r"^[+-]?nan$"


def _jsonb_object(value_sql: str) -> str:
    """Coerce a json/jsonb expression to a jsonb *object*, or an empty object.

    ``json`` has to be cast to ``jsonb`` before any of the jsonb operators work,
    and a SQL NULL, a JSON scalar or a JSON array at the root has no keys to walk
    — all three collapse to ``{}`` so the path walk yields no rows instead of
    erroring or returning NULL.
    """
    return (
        f"CASE WHEN jsonb_typeof({value_sql}::jsonb) = 'object' "
        f"THEN {value_sql}::jsonb ELSE '{{}}'::jsonb END"
    )


#: Recursive descent over a jsonb document, emitting one row per *leaf*: a dotted
#: path and the jsonb value at it. Objects are the only thing recursed into, so an
#: array or a JSON ``null`` is a leaf at its own path (never indexed or dropped),
#: which is what ClickHouse's ``JSONAllPaths`` reports for the same document.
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
    """``floor_to_bucket`` in epoch arithmetic, for servers without ``date_bin``.

    The same grid ``date_bin`` draws: whole multiples of the interval measured from
    ``EPOCH``, or from ``WEEK_ORIGIN`` for a week. ``date_part('epoch', ...)`` reads
    a ``timestamp`` column's wall clock as UTC — the session timezone, which every
    adapter of this family pins — so naive and aware columns land on the same grid.
    The offset is floored, not truncated, so an instant before the origin falls into
    the bucket that starts before it, as ``floor_to_bucket`` says.

    Every interval is a whole number of seconds (``IntervalUnit`` stops at a week),
    which is what lets the bucket be an integer count of seconds after the origin.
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
    """Postgres-backed warehouse adapter mirroring the ClickHouse semantics.

    Maps ClickHouse-specific features to standard SQL:
      - toStartOfInterval → date_bin (PostgreSQL >= 14; see test_connection)
      - JSONAllPaths      → a recursive jsonb_each walk (_JSON_LEAF_WALK) that
                            enumerates full nested leaf paths ("user.address.city"),
                            not just the top-level keys jsonb_object_keys returns
      - GROUPING SETS     → same syntax (Postgres supports it natively)
      - multiIf           → CASE WHEN / THEN
      - LIMIT n BY col    → ROW_NUMBER() OVER (PARTITION BY ...) wrapper
      - countIf/anyIf     → count(*) / min(...) FILTER (WHERE ...)
      - toFloat64OrNull   → a regex-guarded ::double precision cast (Postgres RAISES
                            on a bad cast where ClickHouse returns NULL)

    Everything is UTC: the session timezone is pinned on connect and every window
    bound is an explicit-offset TIMESTAMPTZ literal, so neither a non-UTC server
    nor a non-UTC role can shift a window or a bucket. See
    :mod:`tripl.core.bucketing` for the contract.

    **Known dialect divergence — regex contracts.** ``regex_violation`` compiles the
    stored pattern with Postgres's ``~`` operator, which is POSIX ARE, while the
    Python fallback uses ``re.search`` and ClickHouse uses RE2. All three are
    unanchored partial matches, and all three agree on ordinary patterns (literals,
    character classes, anchors, ``|``, quantifiers, ``\\d``/``\\w``/``\\s``). They do
    NOT agree on everything, and we do not pretend otherwise:

    * ``\\b`` is a word boundary in Python; in POSIX ARE it is a BACKSPACE character
      (the word-boundary escape is ``\\y``). A ``\\b``-anchored pattern therefore
      matches nothing here and flags every row as bad.
    * ``$`` in Python also matches just before a trailing newline; in POSIX ARE it
      only matches at the very end of the string.
    * Python-style named groups (``(?P<name>...)``, ``(?<name>...)``) are not valid
      ARE. A pattern this server will not compile no longer reaches a statement at
      all: ``_probe_contract_regex`` offers it to the server first and the
      expectation is dropped if it is refused, which is the shared rule stated in
      the field contract section of ``BaseAdapter``. Before that, a rejected
      pattern failed the whole contract statement — every other expectation with
      it, and the collection around it — so this bullet used to end "a rejected
      pattern is not a per-expectation problem". It is one now.
    * Lookaround (``(?=``, ``(?!``, ``(?<=``, ``(?<!``) and backreferences are valid
      here — Postgres has had lookbehind constraints since 9.6 and this adapter
      requires 14+ — and valid in Python, but RE2 rejects all of them, so ClickHouse
      ``match()`` and BigQuery ``REGEXP_CONTAINS`` are the ones that refuse such a
      pattern, and refuse it through the same per-expectation probe. The
      divergences do not all point the same way; this one is the other engines'.

    A contract that sticks to portable regex syntax gets identical answers from all
    three warehouses; that is what the conformance gate pins.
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

        # connect_timeout bounds the TCP/handshake; statement_timeout (set
        # server-side via libpq options) caps every query so a runaway
        # base_query is cancelled by Postgres long before the task's hard time limit
        # SIGKILLs the child. statement_timeout is in milliseconds.
        connect_timeout = timeout_seconds if timeout_seconds and timeout_seconds > 0 else None
        # timezone=UTC pins the *session*, not just our literals: an offset-less
        # timestamp column is compared and binned in the session timezone, so a
        # server or role whose TimeZone is, say, Europe/Berlin would otherwise
        # shift every window bound and every bucket edge by its UTC offset. Set
        # through the same libpq `options` channel as statement_timeout so there
        # is exactly one mechanism, applied before the first query runs.
        #
        # standard_conforming_strings=on pins what our own literals MEAN.
        # `_quote_string` escapes a value by doubling the quote and doing nothing
        # else, which is sound only while a backslash is an ordinary character;
        # under the legacy `off` a `\'` escapes the quote instead, so a warehouse
        # value ending in a backslash closes the string early. The values that
        # reach `_quote_string` include end-user event data (the top-N breakdown
        # values), the connection is autocommit, and psycopg sends these
        # parameterless statements over the simple query protocol, which runs
        # every statement in the string — so a literal that closes early is
        # statement injection that commits. The GUC has defaulted to on since
        # PostgreSQL 9.1, but a role or a database can still be ALTERed to off for
        # legacy compatibility, and no server-side default may be allowed to
        # change the meaning of SQL we generated.
        #
        # default_transaction_read_only=on is defence in depth and is deliberately
        # NOT described as the write barrier. With autocommit each statement is its
        # own implicit transaction, so the GUC applies to every one of them, and it
        # covers things no keyword blocklist can name — writes through a function
        # the user's base_query calls, sequence advancement, large-object writes.
        # It is USERSET, so SQL that can run `SET default_transaction_read_only =
        # off` undoes it: the actual barrier is the warehouse credential's own
        # privileges, which is the posture ClickHouse states for itself in
        # `ClickHouseAdapter._schema_rows`. Nothing of ours is affected — every
        # statement this adapter issues is a SELECT and none of them writes a temp table.
        #
        # A SELECT can change a setting too (`set_config(...)`), so every pin is
        # also sent again before every statement (`rearming_cursor`): one changed
        # inside a statement cannot outlive it.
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
        """Probe the server and refuse one too old to bucket time correctly.

        Every time-bucketed query goes through ``date_bin``, which only exists on
        PostgreSQL 14+. Without this check an older server fails much later, deep
        inside a scan or a metric collection, as an opaque "function date_bin(...)
        does not exist". The version comes from the libpq handshake, so the guard
        costs no extra round trip.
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
        """Report a result column's Postgres type, distinguishing arrays.

        psycopg's type registry is keyed by BOTH a type's own oid and its array
        oid, and both lookups return the same ``TypeInfo`` — the ELEMENT's. So
        ``types.get(1007).name`` is ``'int4'``, not ``'int4[]'``, and reporting
        that name verbatim told every downstream classifier that an ``int4[]``
        column was a plain ``int4`` and a ``jsonb[]`` column was ``jsonb``. The
        jsonb case is the one that bites: the JSON path walk emits
        ``"items"::jsonb``, which Postgres refuses for a ``jsonb[]``, so the whole
        scan fails rather than treating the column as an opaque scalar.

        ``oid == info.array_oid`` is the discriminator. A lookup that found a
        ``TypeInfo`` matched either its element oid or its array oid, so equality
        with ``array_oid`` means "this is the array". Types with no array type
        report ``array_oid`` 0, and 0 is not a real oid, so that case cannot
        misfire. The cache stays keyed by oid — element and array are separate
        keys and cache independently.

        Preferred over ``SELECT format_type(oid, NULL)``: that renames every
        SCALAR too (``int4`` -> ``integer``, ``timestamptz`` -> ``timestamp with
        time zone``), which would churn stored ``observed_type`` values and
        ``FactTableColumn.native_type`` for columns that were never broken, and
        it costs a round trip per unseen oid. This costs nothing and moves only
        the names that were wrong.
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

        Must agree with ``tripl.core.bucketing.floor_to_bucket``. ``date_bin``
        measures from whatever origin it is handed, so the origin is what encodes
        the contract: sub-week intervals bin from the epoch, and a week bins from
        ``WEEK_ORIGIN`` (the first Monday) rather than from the epoch itself, which
        was a Thursday. The origin literal carries an explicit ``+00:00`` offset so
        a session running in a non-UTC ``TimeZone`` cannot slide the grid.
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
        """One property (a JSON path of a json/jsonb column) as nullable text.

        ``#>>`` with a ``text[]`` path: the scalar unquoted, a nested value as
        JSON text, and SQL NULL for an absent path or a JSON null — so a
        property behaves like a nullable scalar column in breakdowns and
        contracts (F23, #306). ``#>>`` is defined for both ``json`` and
        ``jsonb``, so no cast is needed. Every segment is held to
        ``json_path_parts``'s grammar and quoted with ``_quote_string``.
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
        """Sorted text[] of the document's TOP-LEVEL keys, for one row.

        This is the *scan* path: it is evaluated once per row across the whole
        window, so its per-row cost is multiplied by every row scanned.

        It deliberately does NOT enumerate nested leaf paths, unlike
        :meth:`get_json_path_samples` below. ClickHouse's ``JSONAllPaths`` returns
        full nested paths essentially for free — it is a columnar metadata read —
        but PostgreSQL has no such primitive, and the recursive ``jsonb_each`` walk
        that produces the same answer costs **~44 microseconds per row**, measured on
        PostgreSQL 18 over a 30k-row fixture with a 4-level document::

            scalar columns only ...     16 ms   (the floor)
            top-level keys (this) ..    245 ms
            nested leaf paths .....    1744 ms  (7x this, 108x the floor)

        ``EXPLAIN`` shows both why and that it is irreducible: the recursive CTE runs
        with ``loops=30000`` — once per row — and rewriting it as a LATERAL join
        (1847 ms) or as an unrolled depth-limited expansion (2976 ms) is no better.
        The walk *alone*, with no grouping at all, already costs 1320 ms. On a 10M-row
        window that is minutes of CPU spent purely on parsing paths.

        So nested paths live where they are both needed and affordable:
        ``get_json_path_samples``, which is bounded by ``sample_row_limit`` (~44 ms)
        and is what the UI uses to show which paths exist and let the user pick one.
        Scan-time grouping only has to tell document *shapes* apart, which top-level
        keys already do.

        The consequence — a coarser "distinct shapes" count on PostgreSQL than on
        ClickHouse — is a real divergence, and is documented as one in the capability
        matrix with these numbers rather than passed off as parity.

        Semantics are unchanged from the nested form except for depth. In particular a
        **SQL NULL** column, or a JSON scalar/array at the *root*, has no keys and
        still yields ``ARRAY[]::text[]`` — an empty array, never NULL, so it groups as
        a value like any other.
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
        """Discover nested JSON paths (and samples) warehouse-side, not row-side.

        Replaces BaseAdapter's fallback, which pulled whole rows back and flattened
        them in Python. One query per JSON column walks the document server-side,
        so the UI sees path candidates from a much wider row sample at a fraction of
        the transfer. The walk is bounded by ``sample_row_limit`` source rows
        (recursion aside, a GROUP BY would otherwise scan the whole source), by
        ``path_limit`` distinct paths and by ``sample_limit`` values per path.

        Samples come back as JSON text (``"foo"``, ``42``, ``{"a":1}``), matching
        ClickHouse's ``toJSONString`` output, which the shared
        ``decode_json_path_value`` helper parses. Paths whose keys the extraction
        expression cannot address are skipped visibly (logged), not silently
        emitted and then broken at scan time.

        ``include_objects`` keeps the walk's non-empty object nodes too, each
        one row's whole object at its own path (see ``BaseAdapter``).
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
        """Have PostgreSQL compile the pattern as a POSIX ARE, over no rows.

        ``'' ~ pattern`` reads no table and still has to build the regex, so a
        pattern ARE rejects raises here, where it costs one expectation, instead
        of from inside the contract statement, where it takes every contract in
        the scan with it.

        Safe to run mid-scan only because the connection is autocommit (see
        ``__init__``): each statement is its own transaction, so a rejected
        pattern leaves nothing aborted behind it. Inside an open transaction this
        probe would poison every statement that followed — the cure would be
        worse than the disease.

        The pattern is quoted with the same helper the contract statement uses,
        so what is offered to the engine is exactly what would be compiled;
        ``standard_conforming_strings`` is pinned on the session, which is what
        makes doubling the quote and nothing else sufficient for both.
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
