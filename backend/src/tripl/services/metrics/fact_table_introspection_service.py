"""Introspect fact-table SQL for bucketed columns and identifier candidates.

Opens a warehouse adapter to read query column shapes without fetching rows,
returning bucketed ``columns`` (``number``, ``string``, ``bool``,
``timestamp``) and ``identifier_candidates`` (:func:`is_identifier_column`,
excluding the timestamp column).

Data-source ownership is enforced via ``services/scans/data_source_scope``
(shared with fact-table saves and SQL metrics). SQL is re-validated as a safe
read-only ``SELECT`` before any warehouse call.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.adapters import registry as adapter_registry
from tripl.core.adapters.base import BaseAdapter, ColumnInfo
from tripl.core.adapters.errors import WarehouseCapabilityError
from tripl.core.adapters.measure_validator import validate_select_sql_safety
from tripl.models.data_source import DataSource
from tripl.services.domain_errors import DomainError
from tripl.services.scans.data_source_scope import load_project_data_source

logger = logging.getLogger(__name__)

# User-safe message for a driver failure (bad SQL, connection, timeout). The driver's
# text is only logged, because it can hold the host or credentials. A
# ``WarehouseCapabilityError`` from building the adapter is tripl's own text and is shown.
_PREVIEW_FAILED_MESSAGE = (
    "Could not read columns from the data source. "
    "Check the SQL statement and the data source connection."
)

# --- Bucketed column types (the only values a FactTable column ``type`` holds) ---
_NUMBER = "number"
_STRING = "string"
_BOOL = "bool"
_TIMESTAMP = "timestamp"

# Exact (post-normalization) tokens that map to ``bool``. Checked before the
# numeric prefixes so ClickHouse ``Bool`` / Postgres ``boolean`` never fall
# through to ``number``.
_BOOL_TYPES: frozenset[str] = frozenset({"bool", "boolean"})

# Leading-token prefixes that map to ``timestamp`` across dialects:
# ClickHouse ``DateTime``/``DateTime64``/``Date``/``Date32``; Postgres
# ``timestamp``/``timestamptz``/``date``/``time``; BigQuery
# ``TIMESTAMP``/``DATETIME``/``DATE``/``TIME``.
_TIMESTAMP_PREFIXES: tuple[str, ...] = ("datetime", "timestamp", "date", "time")

# Leading-token prefixes that map to ``number`` across dialects: ClickHouse
# ``Int*``/``UInt*``/``Float*``/``Decimal``; Postgres ``int*``/``smallint``/
# ``bigint``/``numeric``/``decimal``/``real``/``double``/``money``; BigQuery
# ``INT64``/``FLOAT64``/``NUMERIC``/``BIGNUMERIC``.
_NUMBER_PREFIXES: tuple[str, ...] = (
    "int",
    # Databricks ``tinyint`` (its ``smallint``/``bigint`` are listed below).
    "tinyint",
    "uint",
    "float",
    "double",
    "real",
    "decimal",
    "numeric",
    "bignumeric",
    "smallint",
    "bigint",
    "money",
    # Snowflake ``NUMBER(p,s)`` (its FLOAT is covered above).
    "number",
)

# Exact (post-normalization) tokens that share a numeric prefix but are NOT
# numbers. Checked before the numeric-prefix scan so Postgres ``interval`` (a
# time-span type whose leading token matches the ``int`` prefix) buckets to
# ``string`` rather than being offered as a numeric measure.
_NON_NUMBER_EXACT: frozenset[str] = frozenset({"interval"})

# ClickHouse type wrappers stripped before bucketing the inner type.
_TYPE_WRAPPERS: tuple[str, ...] = ("nullable(", "lowcardinality(")

# --- Identifier-candidate detection ---
# A string column is suggested only when its name or declared warehouse type looks
# like an identifier. Otherwise dimensions such as ``country`` would be suggested too.

# Bare names that are identifiers on their own, matched case-insensitively.
_IDENTIFIER_EXACT_NAMES: frozenset[str] = frozenset({"id", "uuid", "guid"})
# snake_case suffixes, matched case-insensitively (``user_id``, ``DEVICE_UUID``).
_IDENTIFIER_SNAKE_SUFFIXES: tuple[str, ...] = ("_id", "_uuid", "_guid")
# camelCase suffixes (``deviceId``, ``deviceID``, ``sessionUuid``). The
# case-sensitive lower/digit boundary before the suffix is what keeps plain
# words that merely END in "id" — ``paid``, ``valid``, ``android`` — out.
_IDENTIFIER_CAMEL_SUFFIX_RE = re.compile(r"[a-z0-9](?:Id|ID|Uuid|UUID|Guid|GUID)$")
# Declared warehouse types that mark a column as an identifier regardless of
# its name (a UUID-typed column is an identifier by construction). Compared
# against the unwrapped leading type token, lowercased.
_IDENTIFIER_TYPE_TOKENS: frozenset[str] = frozenset({"uuid", "uniqueidentifier"})


def is_identifier_column(name: str, type_name: str = "") -> bool:
    """Return whether a column looks like an identifier by name or declared type.

    Matches exact ``id``/``uuid``/``guid``, ``_id``/``_uuid``/``_guid`` suffixes,
    camelCase ``Id``/``ID``/``Uuid``/``Guid`` after a lower/digit char (excluding
    words like ``paid`` or ``android``), or a declared ``UUID`` warehouse type.
    """
    lowered = name.strip().lower()
    if lowered in _IDENTIFIER_EXACT_NAMES:
        return True
    if lowered.endswith(_IDENTIFIER_SNAKE_SUFFIXES):
        return True
    if _IDENTIFIER_CAMEL_SUFFIX_RE.search(name.strip()):
        return True
    if not type_name:
        return False
    return _leading_token(_unwrap_type(type_name.strip().lower())) in _IDENTIFIER_TYPE_TOKENS


class FactTableIntrospectionError(DomainError, ValueError):
    """A fact-table SQL could not be introspected.

    Carries a user-safe message (no credentials, no stack detail). A 400:
    the request named something it may name, and the query or the warehouse is
    what went wrong.
    """

    status_code = 400


@dataclass(frozen=True)
class FactTableColumn:
    name: str
    # Bucketed type: one of "number" | "string" | "bool" | "timestamp".
    type: str
    # Exact adapter type used by type-directed SQL builders (for example,
    # BigQuery TIMESTAMP vs DATETIME vs DATE).
    native_type: str | None = None


@dataclass(frozen=True)
class FactTableIntrospection:
    columns: list[FactTableColumn]
    # String-typed columns with an identifier signal in their name or declared
    # type (see ``is_identifier_column``), excluding the timestamp column.
    # Order mirrors the projected column order for determinism.
    identifier_candidates: list[str]


def _unwrap_type(normalized: str) -> str:
    """Strip ClickHouse ``Nullable(...)`` / ``LowCardinality(...)`` wrappers.

    Works on an already lowercased string and unwraps in any nesting order
    (``nullable(lowcardinality(string))`` and the reverse) until stable.
    """
    changed = True
    while changed:
        changed = False
        for wrapper in _TYPE_WRAPPERS:
            if normalized.startswith(wrapper) and normalized.endswith(")"):
                normalized = normalized[len(wrapper) : -1].strip()
                changed = True
    return normalized


def _leading_token(normalized: str) -> str:
    """Return the leading identifier token of a type name (``decimal(18,2)`` gives ``decimal``)."""
    token: list[str] = []
    for char in normalized:
        if char.isalnum() or char == "_":
            token.append(char)
        else:
            break
    return "".join(token)


def bucket_warehouse_type(type_name: str) -> str:
    """Map a warehouse type name to ``number``, ``string``, ``bool``, or ``timestamp``.

    Accepts the type spellings of every supported warehouse and unwraps ClickHouse
    ``Nullable`` and ``LowCardinality``.
    Unknown or complex types default to ``string`` (never numeric measures).
    """
    if not type_name:
        return _STRING
    token = _leading_token(_unwrap_type(type_name.strip().lower()))
    if token in _BOOL_TYPES:
        return _BOOL
    if token.startswith(_TIMESTAMP_PREFIXES):
        return _TIMESTAMP
    if token in _NON_NUMBER_EXACT:
        return _STRING
    if token.startswith(_NUMBER_PREFIXES):
        return _NUMBER
    return _STRING


def _close_adapter(adapter: BaseAdapter) -> None:
    """Close the adapter, swallowing a close failure so it can't mask results."""
    try:
        adapter.close()
    except Exception as exc:  # noqa: BLE001 - close failure must not mask the result
        logger.debug("adapter.close() failed after fact-table introspection: %s", exc)


def _run_introspection(data_source: DataSource, sql: str) -> list[ColumnInfo]:
    """Read query column shapes via a sync adapter and always close it.

    Reads projection metadata only (no row sampling, so empty-result queries
    still preview). Wraps adapter errors in ``FactTableIntrospectionError`` with a
    user-safe message. Logs the exception class at WARNING and its text only at DEBUG.
    """
    try:
        adapter = adapter_registry.build_adapter(data_source)
    except WarehouseCapabilityError as exc:
        raise FactTableIntrospectionError(str(exc)) from exc
    except Exception as exc:
        # Log only the exception class at WARNING: driver connection errors can
        # embed host/username (and the constructor receives the decrypted
        # password), which must not flow to log aggregation. Full detail stays
        # at DEBUG for on-call diagnostics.
        logger.warning(
            "Failed to build adapter for fact-table introspection: %s",
            type(exc).__name__,
        )
        logger.debug("Adapter build failure detail", exc_info=True)
        raise FactTableIntrospectionError(_PREVIEW_FAILED_MESSAGE) from exc

    try:
        columns = adapter.get_columns(sql)
    except Exception as exc:
        logger.warning("Fact-table introspection query failed: %s", type(exc).__name__)
        logger.debug("Introspection query failure detail", exc_info=True)
        raise FactTableIntrospectionError(_PREVIEW_FAILED_MESSAGE) from exc
    finally:
        _close_adapter(adapter)

    return columns


async def introspect_fact_table(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    data_source_id: uuid.UUID | None,
    sql: str,
    timestamp_column: str | None = None,
) -> FactTableIntrospection:
    """Introspect fact-table SQL for bucketed columns and identifier candidates.

    ``timestamp_column`` stays in ``columns`` but is left out of ``identifier_candidates``.
    Raises 404 when the data source is missing or out of scope, and 400 when none is given,
    the SQL is not a safe read-only ``SELECT``, or the adapter cannot read it.
    """
    # Defense in depth: the request schemas already gate ``sql`` via the same
    # validator, but re-check here so any direct (non-HTTP) caller cannot reach
    # the adapter with unsafe SQL.
    try:
        sql = validate_select_sql_safety(sql)
    except ValueError as exc:
        raise FactTableIntrospectionError(str(exc)) from exc
    if data_source_id is None:
        msg = "A data source is required to preview fact-table columns."
        raise FactTableIntrospectionError(msg)
    data_source = await load_project_data_source(session, project_id, data_source_id)
    columns = await asyncio.to_thread(_run_introspection, data_source, sql)

    bucketed = [
        FactTableColumn(
            name=column.name,
            type=bucket_warehouse_type(column.type_name),
            native_type=column.type_name,
        )
        for column in columns
    ]
    identifier_candidates = [
        raw.name
        for raw, column in zip(columns, bucketed, strict=True)
        if column.type == _STRING
        and column.name != timestamp_column
        and is_identifier_column(raw.name, raw.type_name)
    ]
    return FactTableIntrospection(
        columns=bucketed,
        identifier_candidates=identifier_candidates,
    )
