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

from tripl.config import settings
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
from tripl.core.adapters.settings import MAX_SCHEMA_DATASETS
from tripl.core.adapters.sql_common import (
    IDENTIFIER_PART_RE,
    SCHEMA_QUERY_TIMEOUT_SECONDS,
    SCHEMA_ROW_LIMIT,
    decode_json_list,
    json_path_parts,
    truncate_sql,
)
from tripl.core.bucketing import EPOCH, format_utc_literal, to_utc
from tripl.core.google_service_account import UnsafeServiceAccount, pinned_service_account_info
from tripl.core.intervals import IntervalUnit
from tripl.core.warehouse_types import ComplexKind, TimeKind, classify_complex
from tripl.json_paths import split_property_field

logger = logging.getLogger(__name__)

# GCP project ids allow letters/digits/hyphens; dataset ids allow
# letters/digits/underscores. Validate the model-derived identifiers before
# interpolating them into the catalog query as defense-in-depth.
_BQ_PROJECT_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9-]*")
_BQ_DATASET_RE = re.compile(r"[a-zA-Z0-9_]+")
# Length limit checked next to the character classes above, so a pathologically
# long id never reaches the catalog SQL.
_BQ_IDENTIFIER_MAX_LEN = 1024

# BigQuery's INFORMATION_SCHEMA.COLUMNS is dataset-qualified, so browsing N
# datasets costs N jobs. Run one job per dataset instead of UNION ALL (where
# one denied dataset fails the whole browse), capped by MAX_SCHEMA_DATASETS
# from core.adapters.settings (shared with dataset_allowlist validation).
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

    ``blocked`` marks leaves under a repeated field, which GoogleSQL cannot
    address with dotted access (they need UNNEST). Blocked leaves are still
    recorded as ``False`` so discovery shows them and selection rejects them.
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
    """Return a sorted mapping of declared STRUCT/RECORD leaf paths to addressability.

    STRUCT paths come from the schema rather than row data, so they are fixed
    for every row and need no warehouse-side enumeration.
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
    if not settings.public_hosts_only:
        return info
    try:
        return pinned_service_account_info(info)
    except UnsafeServiceAccount as exc:
        raise WarehouseCapabilityError(f"BigQuery: {exc}") from None


class BigQueryAdapter(DialectSqlAdapter):
    """BigQuery-backed warehouse adapter.

    Uses service-account JSON from ``password``, ``host`` as GCP project id,
    and ``database`` as default dataset. Time SQL is type-directed via
    ``_time_kind``; REPEATED columns group as JSON text and decode to lists.
    """

    engine_label = "BigQuery"
    _TIME_COLUMN_TYPES = "TIMESTAMP, DATETIME or DATE"
    _SUB_DAY_COLUMN_TYPES = "TIMESTAMP/DATETIME"

    _COUNT = "COUNT"
    _COUNT_IF = "COUNTIF"
    _MIN = "MIN"
    _ROW_NUMBER = "ROW_NUMBER"

    # Class-level defaults because tests and primed instances construct this
    # class with ``object.__new__`` and skip ``__init__``.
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
        # Raise WarehouseCapabilityError so connection checks show the exact
        # message instead of sanitizing a bare ValueError as an auth/host error.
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

        # Attach cost and server-timeout guards to the client's default job
        # config so every query inherits them and ``_client.query(sql)`` stays
        # single-argument for test fakes. ``job_timeout_ms`` makes BigQuery
        # abandon the job even if the worker is killed before ``job.cancel()``.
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
        # Declared leaf paths per STRUCT/RECORD column (mapping path to
        # addressability). A STRUCT's paths come from the schema, not the data,
        # so they are captured alongside the types instead of being enumerated.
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
        """Submit one statement and wait up to the configured deadline.

        On timeout, cancels the job best-effort so it stops scanning server-side
        and raises the timeout error without letting a cancel failure mask it.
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

        Must match ``tripl.core.bucketing.floor_to_bucket``. Function family
        follows the column's declared type (TIMESTAMP, DATETIME, DATE); weeks
        use ``*_TRUNC(..., WEEK(MONDAY))`` and other units anchor at Unix epoch.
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
        """Render a UTC datetime as a literal matching ``time_column``'s type family.

        Normalizes aware datetimes to UTC via ``to_utc`` before formatting so
        ``strftime`` never drops a non-UTC offset. DATE windows are widened to
        whole days upstream by ``_time_condition``.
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
        """Address a declared, non-repeated leaf of a STRUCT/RECORD column.

        Rejects undeclared paths and paths under a repeated field (which need
        UNNEST in GoogleSQL) before SQL execution.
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
        """Extract one property path of a nested column as a nullable STRING.

        Uses ``JSON_VALUE`` on JSON columns (unquoted scalar; NULL for missing,
        null, or container) and ``CAST`` over ``_struct_field_expression`` for
        STRUCT columns.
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
        """Return ``(select_sql, group_sql)`` for a plain column.

        REPEATED columns report their element's scalar type (e.g. STRING), but
        GoogleSQL rejects ``GROUP BY`` on arrays. They are grouped as
        ``TO_JSON_STRING`` text and decoded back to lists via ``_array_decoder``.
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
        """Render an arbitrary string as a single-quoted GoogleSQL literal.

        Escapes backslash first, then quote, CR, and LF (GoogleSQL forbids raw
        newlines in single-quoted literals). Does not delegate to
        ``quote_sql_string_literal``, which strips whitespace and rejects ``''``.
        """
        escaped = (
            value.replace("\\", "\\\\")
            .replace("'", "\\'")
            .replace("\n", "\\n")
            .replace("\r", "\\r")
        )
        return f"'{escaped}'"

    def _json_paths_array_expression(self, column: str) -> str:
        """Return the sorted ``ARRAY<STRING>`` of leaf paths in a nested column.

        Filters ``JSON_KEYS`` interior keys to keep leaves only, and emits a
        literal array for schema-fixed STRUCTs. Not groupable directly; callers
        use ``_json_paths_expression``.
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
        """Return a nested column's leaf-path set as a groupable JSON STRING.

        GoogleSQL rejects ``GROUP BY`` on both computed arrays and literal
        arrays. Wrapping in ``TO_JSON_STRING`` yields a groupable scalar that
        ``_decode_rows`` decodes back to ``list[str]``.
        """
        return f"TO_JSON_STRING({self._json_paths_array_expression(column)})"

    @override
    def json_string_source(self, base_query: str, columns: list[str]) -> str:
        """Parse STRING columns as ``JSON`` via ``SELECT * REPLACE``.

        ``SAFE.PARSE_JSON`` yields NULL on invalid JSON, non-object JSON becomes
        NULL, and ``wide_number_mode => 'round'`` prevents wide numbers from
        nulling a valid document.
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
        """Return validated, deduplicated datasets to browse, capped at ``_MAX_SCHEMA_DATASETS``.

        Default dataset comes first followed by sorted allowlist entries. Validates
        both project and dataset ids as defense-in-depth before SQL interpolation.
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
        """Browse ``INFORMATION_SCHEMA.COLUMNS`` across permitted datasets.

        Shares one ``SCHEMA_ROW_LIMIT`` budget across all datasets and qualifies
        tables outside the default dataset. Unreadable datasets are logged and
        skipped; re-raises only if every dataset fails.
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
        """Compile ``pattern`` in BigQuery RE2 with a table-less zero-byte query.

        A refused pattern inside the contract statement would fail that whole job,
        so it is found here first. ``contract_regex_is_compilable`` memoizes the
        answer, so one adapter judges each distinct pattern once.
        """
        self._run(f"SELECT REGEXP_CONTAINS('', {self._quote_string(pattern)})")

    @override
    def _field_contract_is_inert(self, expectation: FieldContractExpectation) -> bool:
        """Skip shared inert cases and value contracts on REPEATED columns.

        REPEATED columns have no scalar STRING cast, so value contracts are
        skipped and recorded; ``required_null_violation`` stays active.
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
