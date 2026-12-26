from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterator
from datetime import datetime
from functools import partial
from typing import cast, override

from google.cloud import bigquery
from google.oauth2 import service_account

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
from tripl.core.adapters.errors import WarehouseCapabilityError
from tripl.core.adapters.sql_common import (
    IDENTIFIER_PART_RE,
    SCHEMA_QUERY_TIMEOUT_SECONDS,
    SCHEMA_ROW_LIMIT,
    decode_json_list,
    json_path_parts,
    truncate_sql,
)
from tripl.core.bucketing import EPOCH, format_utc_literal, to_utc
from tripl.core.intervals import IntervalUnit
from tripl.core.warehouse_types import ComplexKind, TimeKind, classify_complex
from tripl.json_paths import split_property_field
from tripl.schemas.data_source import MAX_SCHEMA_DATASETS

logger = logging.getLogger(__name__)

# GCP project ids allow letters/digits/hyphens; dataset ids allow
# letters/digits/underscores. Validate the model-derived identifiers before
# interpolating them into the catalog query as defense-in-depth.
_BQ_PROJECT_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9-]*")
_BQ_DATASET_RE = re.compile(r"[a-zA-Z0-9_]+")
# Sane upper bound so a pathologically long identifier can't reach logs/SQL.
# This does not tighten the character class above; currently-valid ids still pass.
_BQ_IDENTIFIER_MAX_LEN = 1024

# How many datasets one schema browse may span. ClickHouse and Postgres cover every
# non-system database/schema in a SINGLE catalog query; BigQuery's
# INFORMATION_SCHEMA.COLUMNS view is dataset-qualified, so covering N datasets costs
# N jobs. A UNION ALL across them would be one job but would make a single
# permission-denied dataset fail the whole browse, which is exactly the failure mode
# the contract forbids. So: one job per dataset, hard-capped, so an autocomplete
# keystroke can never fan out into an unbounded number of billed jobs.
#
# The number itself is declared in ``schemas.data_source`` and only aliased here: it
# is simultaneously the bound this module truncates to and the bound the
# ``dataset_allowlist`` write path validates against, and while it was two literals
# the write path accepted 50 datasets that this one silently dropped to 20. The
# dependency runs schemas -> adapters, the direction ``adapters.registry`` already
# imports ``DEFAULT_BIGQUERY_MAXIMUM_BYTES_BILLED`` in; the reverse is not available,
# because this module imports ``google.cloud.bigquery`` at module scope and the
# schema layer is imported by every API request.
_MAX_SCHEMA_DATASETS = MAX_SCHEMA_DATASETS

# GoogleSQL keeps TIMESTAMP/DATETIME/DATE in separate type families, each with its
# own bucket + trunc functions. Applying the wrong family's function to a column is
# a hard query error, so the family is selected from the column's declared type.
# The same prefixes name the literal types (`TIMESTAMP '...'`, `DATETIME '...'`,
# `DATE '...'`), which is likewise a per-family choice: a TIMESTAMP literal cannot
# be compared against a DATETIME or DATE column.
_BUCKET_FN_PREFIX = {
    TimeKind.timestamp: "TIMESTAMP",
    TimeKind.datetime: "DATETIME",
    TimeKind.date: "DATE",
}

# Literal renderings. TIMESTAMP carries the explicit `+00:00` offset that
# `bucketing.format_utc_literal` emits; DATETIME is a *zone-less* wall clock, so its
# literal must NOT carry an offset (BigQuery rejects one) and instead spells the UTC
# wall clock; DATE keeps the date part only.
_DATETIME_LITERAL_FMT = "%Y-%m-%d %H:%M:%S.%f"
_DATE_LITERAL_FMT = "%Y-%m-%d"

# How deep `JSON_KEYS` walks a JSON value when enumerating paths. ClickHouse's
# JSONAllPaths returns every nested leaf path, so a top-level-only enumeration would
# make the same document look different on each warehouse. There is no "unlimited"
# depth argument, so this is a bound: leaves below it are not discovered.
_JSON_PATH_MAX_DEPTH = 20

# BigQuery spells an array-valued field as mode=REPEATED rather than a distinct type.
_REPEATED_MODE = "REPEATED"


def _walk_struct_fields(
    fields: object,
    prefix: str,
    *,
    blocked: bool,
    out: dict[str, bool],
) -> None:
    """Recurse a RECORD's declared subfields, collecting dotted leaf paths.

    ``blocked`` propagates "this leaf sits underneath a repeated field", which makes
    plain dotted access illegal in GoogleSQL (``ARRAY<STRUCT<...>>`` has no fields —
    it needs UNNEST). Such leaves are still *enumerated* so they stay visible in
    discovery; they are flagged unaddressable and rejected loudly if selected.
    """
    for sub in cast("list[bigquery.SchemaField]", fields):
        name = str(sub.name)
        path = f"{prefix}{name}"
        is_repeated = str(sub.mode or "").upper() == _REPEATED_MODE
        is_struct = classify_complex(str(sub.field_type)) is ComplexKind.struct
        if is_struct and sub.fields:
            _walk_struct_fields(sub.fields, f"{path}.", blocked=blocked or is_repeated, out=out)
            continue
        # A repeated *leaf* is fine: `col`.`tags` is an ARRAY<STRING> value, and
        # TO_JSON_STRING renders it like the JSON array ClickHouse would return.
        out[path] = not blocked


def _declared_struct_paths(field: bigquery.SchemaField) -> dict[str, bool]:
    """The dotted leaf paths a STRUCT/RECORD column declares, path -> addressable.

    Unlike a JSON column, a STRUCT's paths come from the *schema*, not from the rows,
    so they are identical for every row and need no warehouse-side enumeration.
    """
    paths: dict[str, bool] = {}
    root_repeated = str(field.mode or "").upper() == _REPEATED_MODE
    _walk_struct_fields(field.fields, "", blocked=root_repeated, out=paths)
    return dict(sorted(paths.items()))


def _hosted_service_account(info: dict[str, object]) -> dict[str, object]:
    """The key as given; on a hosted instance, one that only talks to Google.

    google-auth POSTs a signed JWT to the key's ``token_uri`` on every token
    refresh, so a tenant's key could otherwise point the server at any host,
    an internal one included. Same rule as an organization's storage key.
    """
    from tripl.config import settings
    from tripl.storage.photo_storage import UnsafeServiceAccount, pinned_service_account_info

    if not settings.public_hosts_only:
        return info
    try:
        return pinned_service_account_info(info)
    except UnsafeServiceAccount as exc:
        raise WarehouseCapabilityError(f"BigQuery: {exc}") from None


class BigQueryAdapter(DialectSqlAdapter):
    """BigQuery-backed warehouse adapter.

    Auth: service-account JSON stored in DataSource.password_encrypted
    (decrypted upstream and passed in as `credentials_json`). The host field
    holds the GCP project_id; database_name holds the default dataset_id used
    when base_query references a bare table name.

    Its own beside the connection and the job runner:
      - buckets           → TIMESTAMP_BUCKET/DATETIME_BUCKET/DATE_BUCKET, and
                            *_TRUNC(..., WEEK(MONDAY)) for weeks
      - nested leaf paths → JSON_KEYS for a JSON column, and the declared field
                            schema for a STRUCT/RECORD column
      - REPEATED columns  → grouped as their JSON text, read back as lists

    Everything time-related is *type-directed*: the bucket function, the comparison
    literal and the very question of whether a column can be a time column at all are
    decided by the column's declared type (see ``_time_kind``), which the adapter
    introspects lazily on first use.
    """

    engine_label = "BigQuery"
    _TIME_COLUMN_TYPES = "TIMESTAMP, DATETIME or DATE"
    _SUB_DAY_COLUMN_TYPES = "TIMESTAMP/DATETIME"

    _COUNT = "COUNT"
    _COUNT_IF = "COUNTIF"
    _MIN = "MIN"
    _ROW_NUMBER = "ROW_NUMBER"

    # Execution controls, as CLASS-level defaults on purpose. Every test module in the
    # suite — and the ZetaSQL conformance gate — builds this adapter with
    # ``object.__new__(BigQueryAdapter)`` to avoid constructing a live client from
    # service-account credentials. Those instances never run ``__init__``, so an
    # instance-only attribute read from a query path would blow up with AttributeError
    # in exactly the tests that exist to protect the query paths. Declaring the
    # defaults on the class keeps an un-initialized adapter behaving like an
    # unconfigured one (no cost guard, default dataset only, and BaseAdapter's
    # no-timeout default), which is the pre-existing behavior.
    _maximum_bytes_billed: int | None = None
    _dataset_allowlist: tuple[str, ...] | None = None

    def __init__(
        self,
        host: str,
        database: str,
        password: str = "",  # service-account JSON
        *,
        location: str | None = None,
        timeout_seconds: int | None = None,
        maximum_bytes_billed: int | None = None,
        dataset_allowlist: list[str] | None = None,
    ) -> None:
        # These three are ``WarehouseCapabilityError`` (a ValueError subclass, so
        # every ``except ValueError`` still catches them) because the connection
        # probe surfaces that type VERBATIM and genericises everything else. As
        # bare ValueErrors they hit the sanitiser's substring hints — "host" and
        # "credentials" — and came out as "could not reach the data source" /
        # "authentication was rejected", sending the operator to look at a network
        # and a password when the real problem is an empty field. They are also
        # quoted verbatim in website/docs/use/troubleshooting.md, which was
        # therefore describing a message the UI never showed.
        if not host:
            raise WarehouseCapabilityError("BigQuery: host (project_id) is required")
        if not password:
            raise WarehouseCapabilityError(
                "BigQuery: service-account JSON credentials are required"
            )
        try:
            info = cast(dict[str, object], json.loads(password))
        except json.JSONDecodeError as exc:
            # The decoder's text is safe to carry: it reports the syntax position
            # ("line 3 column 5 (char 42)"), never the document's contents, so no
            # part of the pasted key can ride out on it.
            msg = f"BigQuery: invalid service-account JSON: {exc}"
            raise WarehouseCapabilityError(msg) from exc
        info = _hosted_service_account(info)
        creds = cast(
            service_account.Credentials,
            service_account.Credentials.from_service_account_info(info),  # type: ignore[no-untyped-call]
        )
        self._timeout_seconds = float(timeout_seconds) if timeout_seconds else None
        self._maximum_bytes_billed = (
            maximum_bytes_billed if maximum_bytes_billed and maximum_bytes_billed > 0 else None
        )
        self._dataset_allowlist = tuple(dataset_allowlist) if dataset_allowlist else None

        # Both guards ride on the client's DEFAULT job config rather than a per-call
        # ``job_config=`` argument, so every statement this adapter will ever issue —
        # including ones added later — inherits them without a call site having to
        # remember. It also keeps ``self._client.query(sql)`` single-argument, which the
        # fake clients in the test suite and the ZetaSQL gate rely on.
        #
        # ``maximum_bytes_billed`` is the cost guard: BigQuery REFUSES a query whose
        # estimate exceeds it, so a runaway scan is rejected before a byte is billed.
        # ``job_timeout_ms`` is the server-side half of the deadline: it makes BigQuery
        # itself abandon the job, so a worker that is SIGKILLed before it can call
        # ``job.cancel()`` still doesn't leave a query burning slots.
        job_config = bigquery.QueryJobConfig(
            default_dataset=f"{host}.{database}" if database else None,
        )
        if self._maximum_bytes_billed is not None:
            job_config.maximum_bytes_billed = self._maximum_bytes_billed
        if self._timeout_seconds is not None:
            job_config.job_timeout_ms = int(self._timeout_seconds * 1000)
        self._client = bigquery.Client(
            project=host,
            credentials=creds,
            location=location,
            default_query_job_config=job_config,
        )
        self._project = host
        self._dataset = database
        self._allowed_columns: set[str] = set()
        # Declared type per column, captured during get_columns. The bucket and
        # time-window SQL are type-directed (TIMESTAMP vs DATETIME vs DATE), so the
        # adapter has to remember what the warehouse actually said.
        self._column_types: dict[str, str] = {}
        # Declared leaf paths per STRUCT/RECORD column (path -> addressable). A
        # STRUCT's paths come from the schema, not the data, so they are captured
        # alongside the types instead of being enumerated by a query.
        self._struct_paths: dict[str, dict[str, bool]] = {}
        # Columns declared mode=REPEATED. BigQuery does not give an array its own
        # *type* — an ARRAY<STRING> column reports field_type STRING — so array-ness
        # is only visible in the mode, and it has to be remembered: a repeated column
        # is an ARRAY value, which GoogleSQL can neither GROUP BY nor CAST to STRING.
        self._repeated_columns: set[str] = set()

    @override
    def close(self) -> None:
        self._client.close()  # type: ignore[no-untyped-call]

    def _run_query(
        self, sql: str, *, timeout_cap: float | None = None
    ) -> bigquery.table.RowIterator:
        """Submit one statement and wait for it, bounded by the configured deadline.

        Every BigQuery statement this adapter issues goes through here. It used to be
        the ONLY warehouse adapter with no deadline at all: ClickHouse gets
        ``send_receive_timeout``, Postgres gets ``statement_timeout``, and BigQuery got
        a bare ``job.result()`` that waits forever — so a pathological ``base_query``
        pinned a worker slot until the task time limit killed it.

        On timeout the job is CANCELLED best-effort. A BigQuery job outlives the client
        that started it: giving up on the wait does nothing to the job, which keeps
        scanning (and billing) server-side. ``cancel()`` is the only thing that stops
        it, and it is best-effort by nature — the cancel RPC can itself fail, and the
        job may already have finished — so a failure to cancel is logged, never allowed
        to mask the timeout the caller actually needs to see.
        """
        job = self._client.query(sql)
        deadline = self._query_deadline(timeout_cap)
        try:
            if deadline is None:
                return job.result()
            return job.result(timeout=deadline)
        except TimeoutError as exc:
            # google-cloud-bigquery raises concurrent.futures.TimeoutError, which IS the
            # builtin TimeoutError on the Python this runs on.
            self._cancel(job)
            if deadline is None:
                raise
            raise self._timeout_error(deadline, exc) from exc

    def _cancel(self, job: object) -> None:
        """Best-effort cancel of a timed-out job. Never raises."""
        try:
            cancel = job.cancel  # type: ignore[attr-defined]
            cancel()
        except Exception:
            logger.warning("BQ: could not cancel timed-out job", exc_info=True)

    def _run(
        self, sql: str, params: ValueBinder | None = None, *, timeout_cap: float | None = None
    ) -> tuple[list[str], list[tuple[object, ...]]]:
        del params  # its values are literals in the statement
        iterator = self._run_query(sql, timeout_cap=timeout_cap)
        names = [field.name for field in iterator.schema]
        rows = [tuple(row.values()) for row in iterator]
        return names, rows

    def _new_params(self) -> LiteralBinder:
        return LiteralBinder(self._quote_string)

    def _quote_ident(self, name: str) -> str:
        """``name`` in backticks; refuses one BigQuery would not take as a result column.

        Refused rather than escaped: a spec key is the one name here that no
        other check has seen.
        """
        if not IDENTIFIER_PART_RE.match(name):
            msg = f"Invalid identifier: {name!r}"
            raise ValueError(msg)
        return f"`{name}`"

    def _bucket_expression(self, time_column: str, interval_code: str) -> str:
        """Translate an interval code into GoogleSQL bucket SQL.

        Must agree with ``tripl.core.bucketing.floor_to_bucket``.

        The bucket function is chosen by the column's *declared* type, not assumed:
        GoogleSQL keeps TIMESTAMP (an instant) and DATETIME (a zone-less wall
        clock) in separate type families and rejects a TIMESTAMP_* function applied
        to a DATETIME column. DATE has no time-of-day, so a sub-day interval on a
        DATE column is a configuration error rather than something to silently round.

        Weeks use ``*_TRUNC(..., WEEK(MONDAY))``: a 7-day ``*_BUCKET`` bins off the
        function's origin, and the contract says weeks start on Monday.

        The bucket origin is passed *explicitly* as the Unix epoch. GoogleSQL's
        ``*_BUCKET`` default origin is 1950-01-01, not the epoch; that happens to be a
        whole number of days away from the epoch (7305), so every sub-day interval
        would land on the same boundaries anyway — but the contract anchors at the
        epoch, so say so rather than relying on a coincidence.
        """
        spec = self._bucket_interval(time_column, interval_code)
        kind = self._time_kind(time_column)
        col = f"`{self._validate_column(time_column)}`"
        prefix = _BUCKET_FN_PREFIX[kind]

        if spec.unit is IntervalUnit.week:
            # TIMESTAMP_TRUNC takes a timezone; DATETIME/DATE are zone-less and do
            # not. Pin TIMESTAMP to UTC so a non-UTC project default cannot shift the
            # week boundary.
            zone = ", 'UTC'" if kind is TimeKind.timestamp else ""
            return f"{prefix}_TRUNC({col}, WEEK(MONDAY){zone})"
        origin = self._time_literal(time_column, EPOCH)
        width = f"INTERVAL {spec.count} {spec.unit.value.upper()}"
        return f"{prefix}_BUCKET({col}, {width}, {origin})"

    def _time_literal(self, time_column: str, value: datetime) -> str:
        """Render a UTC datetime as a literal comparable against ``time_column``.

        The literal *type* has to match the column's type family: GoogleSQL will not
        compare a ``TIMESTAMP`` literal against a ``DATETIME`` or ``DATE`` column, so
        emitting ``TIMESTAMP '...'`` everywhere is a hard query error on two of the
        three supported column types.

        Everything is normalized to UTC first (``to_utc``). ``strftime`` on an aware
        non-UTC datetime silently drops the offset and writes the wrong wall clock,
        which is exactly how a window ends up shifted by hours without failing.

        A DATE literal is the value's UTC day; ``_time_condition`` widens the window
        to whole days first (``date_column_window``).
        """
        kind = self._time_kind(time_column)
        moment = to_utc(value)
        if kind is TimeKind.timestamp:
            return f"TIMESTAMP '{format_utc_literal(moment)}'"
        if kind is TimeKind.datetime:
            return f"DATETIME '{moment.strftime(_DATETIME_LITERAL_FMT)}'"
        return f"DATE '{moment.strftime(_DATE_LITERAL_FMT)}'"

    def _complex_kind(self, column: str) -> ComplexKind:
        """How a nested column must be addressed: a JSON document or a STRUCT.

        Falls back to JSON when the column's type was never introspected, preserving
        the behavior of callers that reach a JSON path without a preceding
        ``get_columns``.
        """
        type_name = self._column_types.get(column)
        if type_name is None:
            return ComplexKind.json
        kind = classify_complex(type_name)
        if kind is None:
            msg = (
                f"BigQuery: column {column!r} has scalar type {type_name} and holds no "
                "nested paths. Only JSON and STRUCT/RECORD columns can be path-expanded."
            )
            raise ValueError(msg)
        if kind is ComplexKind.map:
            msg = f"BigQuery: column {column!r} has unsupported nested type {type_name}."
            raise ValueError(msg)
        return kind

    def _struct_field_expression(self, column: str, parts: list[str]) -> str:
        """Address a leaf of a STRUCT/RECORD column with dotted field access.

        A STRUCT is *not* a JSON document: ``JSON_QUERY`` does not apply to it, and its
        legal paths are exactly the ones the schema declares. A path that is not
        declared — or one buried under a repeated field, which GoogleSQL can only reach
        through UNNEST — is rejected here rather than compiled into SQL that either
        fails opaquely in a worker or silently drops the field.
        """
        declared = self._struct_paths.get(column, {})
        path = ".".join(parts)
        addressable = declared.get(path)
        if addressable is None:
            known = ", ".join(declared) or "<none>"
            msg = (
                f"BigQuery: {path!r} is not a declared field of STRUCT column "
                f"{column!r}. Known paths: {known}"
            )
            raise ValueError(msg)
        if not addressable:
            msg = (
                f"BigQuery: STRUCT path {column}.{path} is nested inside a repeated "
                "(ARRAY) field. GoogleSQL cannot address it with dotted field access — "
                "it needs UNNEST, which this adapter does not generate. Select a path "
                "outside the repeated field."
            )
            raise ValueError(msg)
        fields = "".join(f".`{part}`" for part in parts)
        return f"`{column}`{fields}"

    def _json_path_expression(self, column: str, path: str) -> str:
        parts = json_path_parts(path)
        col = self._validate_column(column)
        if self._complex_kind(col) is ComplexKind.struct:
            return f"TO_JSON_STRING({self._struct_field_expression(col, parts)})"
        return f"TO_JSON_STRING(JSON_QUERY(`{col}`, '$.{'.'.join(parts)}'))"

    def _string_value_expression(self, column: str) -> str:
        """A scalar column as text, NULL as ``''``.

        A REPEATED column is refused: GoogleSQL has no cast from an ARRAY to
        STRING, so the statement would only fail once a worker runs it.
        """
        col = self._validate_column(column)
        if col in self._repeated_columns:
            msg = (
                f"BigQuery: column {col!r} is REPEATED (an ARRAY) and cannot be used as a "
                "breakdown or grouped-event column — GoogleSQL cannot cast an ARRAY to a "
                "single STRING value, nor group by one. Choose a scalar column."
            )
            raise ValueError(msg)
        return f"IFNULL(CAST(`{col}` AS STRING), '')"

    def _property_value_expression(self, column: str, path: str) -> str:
        """One property (a JSON path of a nested column) as a nullable STRING.

        ``JSON_VALUE`` on a JSON column: the scalar unquoted, and NULL for an
        absent path, a JSON null or a container — so a property behaves like a
        nullable scalar column in breakdowns and contracts (F23, #306). A STRUCT
        field goes through ``_struct_field_expression``, which only addresses
        declared, non-repeated paths, and is cast like a scalar column.
        """
        parts = json_path_parts(path)
        col = self._validate_column(column)
        if self._complex_kind(col) is ComplexKind.struct:
            return f"CAST({self._struct_field_expression(col, parts)} AS STRING)"
        return f"JSON_VALUE(`{col}`, '$.{'.'.join(parts)}')"

    def _field_value_expression(self, field: str) -> str:
        """``_string_value_expression`` for a scalar column or a property entry."""
        if split_property_field(field) is None:
            return self._string_value_expression(field)
        return f"IFNULL({self._field_operand(field)}, '')"

    @override
    def _regular_column_sql(self, column: str) -> tuple[str, str]:
        """``(select_sql, group_sql)`` for a plain (non-nested) column.

        A REPEATED scalar column (``ARRAY<STRING> tags``) carries no distinct *type* —
        it reports field_type STRING — so it is classified as a plain scalar and used to
        be selected and grouped by directly. That is ``GROUP BY <array>``, which
        GoogleSQL rejects, so such a column is grouped by its ``TO_JSON_STRING``
        rendering and decoded back to a list on the way out.

        This is a real dialect divergence, not a workaround: ClickHouse *can* group by
        an ``Array(String)`` and returns the group key as a list. BigQuery cannot, so the
        array is round-tripped through its JSON text to get a groupable scalar. The
        observable result is deliberately the same on both warehouses — one group per
        distinct array value (order-sensitive on both), surfaced to callers as a
        ``list``.
        """
        col = self._validate_column(column)
        if col not in self._repeated_columns:
            return f"`{col}`", f"`{col}`"
        group_sql = f"TO_JSON_STRING(`{col}`)"
        return f"{group_sql} AS `{col}`", group_sql

    @override
    def _array_decoder(self, column: str) -> Callable[[object], object] | None:
        """A REPEATED column reads back from the JSON text ``_regular_column_sql`` groups by."""
        if column not in self._repeated_columns:
            return None
        return partial(decode_json_list, engine=self.engine_label)

    @override
    def _output_alias(self, name: str, source_alias: str) -> str:
        """BigQuery refuses a dot in a result-field name, even inside backticks."""
        return source_alias if "." in name else self._quote_ident(name)

    def _quote_string(self, value: str) -> str:
        """A GoogleSQL single-quoted literal holding an arbitrary string value.

        GoogleSQL has no ``''`` escape — the escape character is a BACKSLASH — and a
        quoted (non-triple) literal may not contain a raw newline or carriage return:
        those are an "Unclosed string literal". Both facts were verified against
        ZetaSQL for the sibling helper ``measure_validator.quote_sql_string_literal``,
        whose docstring records the verdicts; this method had only the first half, so
        any value carrying a newline produced a literal that spanned lines and failed
        the statement outright.

        That is a correctness and availability bug rather than an injection one: a
        value can only ever add PAIRED quotes, never an odd one. What it costs is the
        run. Several callers hand this an already-validated identifier, but several do
        not: a breakdown's top-N values, a grouped event-type value and a discovered
        JSON path are warehouse DATA, and an enum option and a contract regex are
        analyst text that ``schemas.field_definition`` bounds only by length and
        compilability — neither of which excludes a line terminator. Nothing sanitises
        any of those on the way to a literal, so one row carrying a newline fails the
        chunk for as long as that value stays in the top N, which for a high-volume
        value is indefinitely.

        Escaping order is load-bearing: the backslash is doubled FIRST, so a value
        ending in a backslash cannot escape the closing quote, and an input containing
        the two characters ``\\n`` is not confused with a real newline.

        Deliberately NOT delegating to ``quote_sql_string_literal``. That helper serves
        the visual condition builder, where its input is one analyst-typed filter
        value: it ``strip()``s and rejects the empty string and NUL. Both are wrong
        here. A breakdown value's leading/trailing whitespace is part of the group key,
        so stripping would merge ``"a"`` and ``"a "`` into one group and misattribute
        their counts; and the empty string is the legitimate NULL-collapsed group value
        that ``_contract_where_clause`` compares against. Raising on a pathological
        character would likewise turn a warehouse-supplied value into a failed run,
        which is the failure mode this fix exists to remove.
        """
        escaped = (
            value.replace("\\", "\\\\")
            .replace("'", "\\'")
            .replace("\n", "\\n")
            .replace("\r", "\\r")
        )
        return f"'{escaped}'"

    def _json_paths_array_expression(self, column: str) -> str:
        """The sorted ARRAY<STRING> of nested leaf paths held by a nested column.

        Mirrors ClickHouse's ``arraySort(JSONAllPaths(col))``, whose elements are the
        *leaf* paths of the document (``user.address.city``), not its top-level keys.
        BigQuery's ``JSON_KEYS(col, depth)`` returns every key down to ``depth``,
        interior ones included, so an interior key is dropped by keeping only the keys
        that no other key extends with a ``.`` — what is left is the leaf set.

        A STRUCT column has no data-dependent shape: its paths are declared by the
        schema and identical for every row, so they are emitted as an array literal
        rather than computed per row.

        This is the ARRAY form. It is NOT groupable — see ``_json_paths_expression``,
        which is what every caller actually selects and groups by.
        """
        col = self._validate_column(column)
        if self._complex_kind(col) is ComplexKind.struct:
            paths = self._struct_paths.get(col, {})
            if not paths:
                return "ARRAY<STRING>[]"
            return "[" + ", ".join(self._quote_string(path) for path in paths) + "]"
        keys = f"JSON_KEYS(`{col}`, {_JSON_PATH_MAX_DEPTH})"
        return (
            f"(SELECT ARRAY_AGG(_path ORDER BY _path) FROM UNNEST({keys}) AS _path "
            f"WHERE NOT EXISTS("
            f"SELECT 1 FROM UNNEST({keys}) AS _child "
            f"WHERE STARTS_WITH(_child, CONCAT(_path, '.'))))"
        )

    def _json_paths_expression(self, column: str) -> str:
        """The leaf-path set of a nested column, as a GROUP-BY-able scalar STRING.

        Every caller puts this in both the SELECT list and the GROUP BY, and GoogleSQL
        rejects an ARRAY in a GROUP BY outright — the computed JSON form with
        ("Grouping by expressions of type ARRAY is not allowed") and the constant STRUCT
        form just as hard ("Cannot GROUP BY literal values"). Both were verified against
        ZetaSQL. So the array is rendered to its JSON text, which is a scalar and groups
        fine, and the *paths semantics are unchanged*: still the sorted set of dotted
        nested leaf paths, one group per distinct path-set.

        The JSON string is an implementation detail of the SQL, not of the row contract:
        ``_decode_rows`` turns it back into the ``list[str]`` that ``BaseAdapter``
        documents and that the cardinality analyzer requires.
        """
        return f"TO_JSON_STRING({self._json_paths_array_expression(column)})"

    @override
    def json_string_source(self, base_query: str, columns: list[str]) -> str:
        """Parse STRING columns as ``JSON`` in a wrapper over ``base_query``.

        ``SELECT * REPLACE`` keeps every other column as it was. ``SAFE.PARSE_JSON``
        answers NULL for text that is not JSON instead of failing the job, and a
        value that parses but is not an object (a bare scalar, an array) is
        NULL too, so either reads as a row that carries none of the keys.
        ``wide_number_mode => 'round'`` keeps a number too wide for a FLOAT64
        from turning a whole valid document into NULL. The parse runs once per
        row the statement reads, which every caller already bounds.
        """
        replacements: list[str] = []
        for column in columns:
            if not IDENTIFIER_PART_RE.match(column):
                msg = f"BigQuery: invalid column name {column!r}"
                raise ValueError(msg)
            quoted = self._quote_ident(column)
            replacements.append(f"{self._json_object_or_null(quoted)} AS {quoted}")
        if not replacements:
            return base_query
        return f"SELECT * REPLACE ({', '.join(replacements)}) FROM ({base_query}) AS _json_src"

    def _json_object_or_null(self, quoted: str) -> str:
        parsed = f"SAFE.PARSE_JSON({quoted}, wide_number_mode => 'round')"
        return f"IF(JSON_TYPE({parsed}) = 'object', {parsed}, NULL)"

    def get_columns(self, base_query: str) -> list[ColumnInfo]:
        schema = self._run_query(f"SELECT * FROM ({base_query}) AS _src LIMIT 0").schema
        columns: list[ColumnInfo] = []
        struct_paths: dict[str, dict[str, bool]] = {}
        repeated: set[str] = set()
        for field in schema:
            type_name = str(field.field_type)
            mode = str(field.mode).upper()
            columns.append(
                ColumnInfo(
                    name=field.name,
                    type_name=type_name,
                    is_nullable=mode != "REQUIRED",
                )
            )
            if mode == _REPEATED_MODE:
                repeated.add(str(field.name))
            if classify_complex(type_name) is ComplexKind.struct:
                struct_paths[str(field.name)] = _declared_struct_paths(field)
        self._struct_paths = struct_paths
        self._repeated_columns = repeated
        return self._remember_columns(base_query, columns)

    def _schema_datasets(self) -> list[str]:
        """The datasets one schema browse spans: validated, deduped, ordered, bounded.

        The connection's default dataset is always first and can never be squeezed out
        by the allowlist; the rest are sorted, so the browse is deterministic no matter
        what order the allowlist was saved in. With no allowlist configured this is
        exactly the single default dataset — the pre-existing behavior and the
        pre-existing cost, so turning this on cannot silently multiply anyone's job
        count.

        project/dataset ids come only from the validated DataSource model, never from a
        request; they are still validated before being interpolated into the catalog
        query, as defense-in-depth. An allowlist entry is validated with exactly the
        same rule as the default dataset — the allowlist is a new way to *reach* the
        interpolation, so it must not be a new way to *weaken* it.
        """
        if len(self._project) > _BQ_IDENTIFIER_MAX_LEN or not _BQ_PROJECT_RE.fullmatch(
            self._project
        ):
            raise ValueError(f"Invalid BigQuery project id: {self._project!r}")

        ordered: list[str] = [self._dataset] if self._dataset else []
        ordered.extend(
            sorted({name for name in (self._dataset_allowlist or ()) if name != self._dataset})
        )
        for name in ordered:
            if len(name) > _BQ_IDENTIFIER_MAX_LEN or not _BQ_DATASET_RE.fullmatch(name):
                raise ValueError(f"Invalid BigQuery dataset id: {name!r}")
        if not ordered:
            msg = "BigQuery: no dataset configured — set a default dataset or a dataset allowlist"
            raise ValueError(msg)
        if len(ordered) > _MAX_SCHEMA_DATASETS:
            logger.warning(
                "BQ schema introspection: %s datasets configured, browsing the first %s",
                len(ordered),
                _MAX_SCHEMA_DATASETS,
            )
        return ordered[:_MAX_SCHEMA_DATASETS]

    def _schema_rows(self) -> Iterator[tuple[object, ...]]:
        """Catalog introspection across every permitted dataset, qualified like the rest.

        ClickHouse and Postgres span every non-system database/schema and QUALIFY names
        that live outside the connection default (`analytics.orders`), leaving names
        inside it bare (`events`). The frontend depends on that convention: a table name
        carries at most one dot, and only when it sits outside the default. BigQuery used
        to be the odd one out — default dataset only, every name bare — so a source whose
        tables lived in a second dataset simply had no autocomplete.

        The cost is bounded on three axes: at most ``_MAX_SCHEMA_DATASETS`` jobs, at most
        ``SCHEMA_ROW_LIMIT`` rows across ALL of them (the LIMIT shrinks as the budget is
        spent, so the total is a budget rather than a per-dataset allowance), and each job
        deadlined.

        A dataset the credentials cannot read is a *partial* failure, not a total one: it
        is logged and skipped, and the datasets that did work still return their tables.
        Only a browse where every single dataset failed re-raises — silently returning an
        empty catalog there would look exactly like "this project has no tables", which is
        the wrong thing to tell a user staring at an empty autocomplete.
        """
        datasets = self._schema_datasets()
        budget = SCHEMA_ROW_LIMIT
        failures: list[tuple[str, Exception]] = []
        succeeded = 0

        for dataset in datasets:
            if budget <= 0:
                logger.warning(
                    "BQ schema introspection: %s-row budget exhausted, skipping dataset %r "
                    "and any after it",
                    SCHEMA_ROW_LIMIT,
                    dataset,
                )
                break
            sql = (
                "SELECT table_name, column_name, data_type "
                f"FROM `{self._project}.{dataset}.INFORMATION_SCHEMA.COLUMNS` "
                f"ORDER BY table_name, ordinal_position LIMIT {budget}"
            )
            logger.debug("BQ schema introspection query: %s", truncate_sql(sql))
            try:
                _, rows = self._run(sql, timeout_cap=SCHEMA_QUERY_TIMEOUT_SECONDS)
            except Exception as exc:
                logger.warning(
                    "BQ schema introspection skipped dataset %r: %s", dataset, exc, exc_info=True
                )
                failures.append((dataset, exc))
                continue

            succeeded += 1
            budget -= len(rows)
            for table_name, column_name, data_type in rows:
                yield dataset, table_name, column_name, data_type, dataset == self._dataset

        if succeeded == 0 and failures:
            raise failures[0][1]

    @override
    def _probe_contract_regex(self, pattern: str) -> None:
        """Have BigQuery compile the pattern with RE2, scanning nothing.

        A statement with no FROM processes no bytes, so the probe costs a job and
        no billed data — which is the only reason a round trip is affordable on
        the engine that bills by the byte.

        One job per DISTINCT pattern per adapter, memoized by
        ``contract_regex_is_compilable``: a config with no regex contract issues
        none at all, and the one that has a regex contract on ten event-type
        groups still issues one. The alternative — compiling the pattern into the
        contract statement and letting a rejection fail the job — is what
        the probe is there to avoid, since that job is
        the one that reads the whole window.
        """
        self._run(f"SELECT REGEXP_CONTAINS('', {self._quote_string(pattern)})")

    @override
    def _field_contract_is_inert(self, expectation: FieldContractExpectation) -> bool:
        """The shared inert cases, and a value contract on a REPEATED column.

        Such a column has no scalar text to test. A worker replays contracts
        declared long ago, so this one is skipped and recorded instead of
        raising, which would cost the event type its other contracts too. A
        required contract is pure NULL logic and stays.
        """
        if super()._field_contract_is_inert(expectation):
            return True
        if (
            expectation.drift_type == "required_null_violation"
            or expectation.field_name not in self._repeated_columns
        ):
            return False
        logger.warning(
            "BQ field contract skipped: column %r is REPEATED (an ARRAY) and has no "
            "scalar STRING rendering, so its %s contract cannot be compiled. The "
            "other contracts in this scan still run.",
            expectation.field_name,
            expectation.drift_type,
        )
        self._skip_field_contract(expectation)
        return True

    def _cast_text(self, expr: str) -> str:
        return f"CAST({expr} AS STRING)"

    def _contract_text(self, field: str) -> str:
        return self._field_value_expression(field)

    def _regex_mismatch(self, value: str, pattern: str) -> str:
        return f"NOT REGEXP_CONTAINS({value}, {pattern})"

    def _out_of_range(self, value: str, expectation: FieldContractExpectation) -> str:
        return double_out_of_range(f"SAFE_CAST({value} AS FLOAT64)", expectation)
