from __future__ import annotations

import math
from typing import Any

from tripl.core.adapters import snowflake_sql
from tripl.core.adapters.base import ColumnInfo
from tripl.core.adapters.dialect_sql_adapter import ValueBinder
from tripl.core.adapters.errors import WarehouseCapabilityError
from tripl.core.adapters.snowflake_expr import SnowflakeExpressions
from tripl.core.adapters.snowflake_sql import (
    Params,
    field_type_name,
    load_private_key,
    object_name,
    type_name_of,
)

# Snowflake's error numbers for a statement that was cancelled (the driver's own
# deadline cancels it) and for one that hit STATEMENT_TIMEOUT_IN_SECONDS.
_CANCELLED_ERRNOS = frozenset({604, 630})


def _schema_key(name: str) -> str:
    """How ``information_schema`` spells a schema name a user typed.

    An unquoted identifier is stored upper-cased (``public`` is ``PUBLIC``);
    any other name was created quoted and is stored exactly as written.
    """
    return name.upper() if object_name(name) == name else name


class SnowflakeAdapter(SnowflakeExpressions):
    """Snowflake adapter over :class:`SnowflakeExpressions` and :class:`DialectSqlAdapter`.

    Uses ``host`` as account id/hostname, ``database`` as database, ``username``
    as user, and ``password`` as password or PEM key. Binds values as ``:N``
    positional parameters; only ``AggregateSpec.filter_sql`` is injected raw.
    Pins session ``TIMEZONE`` to UTC.

    Declared divergences:
    * Scan JSON shapes use top-level keys (``OBJECT_KEYS``); nested discovery
      uses ``BaseAdapter.get_json_path_samples``.
    * Regex contracts use POSIX ERE + ``\\d``/``\\w``/``\\s`` via ``REGEXP_INSTR``.
    * Only ``VARIANT`` and semi-structured ``OBJECT`` columns expand paths.
    """

    # Class-level defaults, for the same reason BigQueryAdapter has them: the unit
    # tests build adapters with ``object.__new__`` and seed only what they use.
    _database: str = ""
    _schema: str = "PUBLIC"
    _schema_allowlist: tuple[str, ...] = ()

    def __init__(
        self,
        host: str,
        database: str,
        username: str = "",
        password: str = "",
        *,
        account: str,
        warehouse: str,
        auth_type: str = "password",
        role: str | None = None,
        schema: str | None = None,
        schema_allowlist: list[str] | None = None,
        timeout_seconds: int | None = None,
    ) -> None:
        if not account or not host:
            raise WarehouseCapabilityError("Snowflake: the account identifier is required")
        if not warehouse:
            raise WarehouseCapabilityError("Snowflake: the virtual warehouse is required")
        if not username:
            raise WarehouseCapabilityError("Snowflake: the user name is required")
        if not password:
            raise WarehouseCapabilityError(
                "Snowflake: a password or, for key-pair sign-in, the private key is required"
            )

        self._timeout_seconds = float(timeout_seconds) if timeout_seconds else None
        self._database = database
        self._schema = schema or "PUBLIC"
        self._schema_allowlist = tuple(schema_allowlist or ())
        self._allowed_columns = set()
        self._column_types = {}
        self._described = None
        self._conn = self._connect(
            account, host, username, password, auth_type, warehouse, role, schema
        )

    def _connect(
        self,
        account: str,
        host: str,
        username: str,
        password: str,
        auth_type: str,
        warehouse: str,
        role: str | None,
        schema: str | None,
    ) -> Any:
        connector = snowflake_sql.import_driver()
        timeout = self._timeout_seconds
        # TIMEZONE pins the session to UTC: LTZ values, CONVERT_TIMEZONE and every
        # window literal are read in it. STATEMENT_TIMEOUT_IN_SECONDS makes the
        # warehouse itself cancel a runaway statement — the server-side half of the
        # deadline, which holds even if this worker dies before its own cancel.
        session: dict[str, object] = {
            "TIMEZONE": "UTC",
            "QUERY_TAG": "tripl",
            "CLIENT_TELEMETRY_ENABLED": False,
        }
        if timeout is not None:
            session["STATEMENT_TIMEOUT_IN_SECONDS"] = math.ceil(timeout)
        kwargs: dict[str, object] = {
            "account": account,
            "host": host,
            "port": 443,
            "protocol": "https",
            "user": username,
            "warehouse": warehouse,
            "database": self._database or None,
            "schema": schema or None,
            "role": role or None,
            "session_parameters": session,
            # Values are bound server-side as :1, :2 ... (see ``Params``), and no
            # client-side %-formatting ever touches a base query.
            "paramstyle": "numeric",
            "application": "tripl",
            "client_session_keep_alive": False,
            "client_store_temporary_credential": False,
            # A missing warehouse/database/schema fails the connection test with
            # Snowflake's own message instead of the first scan.
            "validate_default_parameters": True,
        }
        if timeout is not None:
            # The 5.x driver's names for what 4.x called network_timeout (query
            # and request wall clocks) and socket_timeout (connect and retry).
            seconds = math.ceil(timeout)
            kwargs["login_timeout"] = seconds
            kwargs["query_timeout"] = seconds
            kwargs["request_timeout"] = seconds
            kwargs["connect_timeout"] = seconds
            kwargs["retry_timeout"] = seconds
        if auth_type == "key_pair":
            kwargs["authenticator"] = "SNOWFLAKE_JWT"
            kwargs["private_key"] = load_private_key(password)
        else:
            kwargs["password"] = password
        return connector.connect(**kwargs)

    # ------------------------------------------------------------------ #
    # execution
    # ------------------------------------------------------------------ #

    def _run(
        self, sql: str, params: ValueBinder | None = None, *, timeout_cap: float | None = None
    ) -> tuple[list[str], list[tuple[object, ...]]]:
        """Execute one statement under per-statement ``STATEMENT_TIMEOUT_IN_SECONDS``.

        Applies any ``timeout_cap`` via ``_statement_params`` and turns
        Snowflake cancel errors (``_CANCELLED_ERRNOS``) into ``TimeoutError``.
        """
        deadline = self._query_deadline(timeout_cap)
        values = params.values if isinstance(params, Params) and params.values else None
        statement_params = (
            {"STATEMENT_TIMEOUT_IN_SECONDS": math.ceil(deadline)} if deadline is not None else None
        )
        cursor = self._conn.cursor()
        try:
            cursor.execute(sql, values, _statement_params=statement_params)
            names = [str(column[0]) for column in cursor.description or []]
            rows = [tuple(row) for row in cursor.fetchall()]
        except Exception as exc:
            if deadline is not None and getattr(exc, "errno", None) in _CANCELLED_ERRNOS:
                raise self._timeout_error(deadline, exc) from exc
            raise
        finally:
            self._close_cursor(cursor)
        return names, rows

    def _probe_contract_regex(self, pattern: str) -> None:
        """Have the warehouse compile the pattern, reading no table."""
        params = Params()
        self._run(f"SELECT REGEXP_INSTR('', {params.bind(pattern)})", params)

    # ------------------------------------------------------------------ #
    # introspection
    # ------------------------------------------------------------------ #

    def get_columns(self, base_query: str) -> list[ColumnInfo]:
        """Return columns and types via ``cursor.describe`` without running the query.

        Compiles metadata only (no warehouse scan), bounded by the session's
        ``STATEMENT_TIMEOUT_IN_SECONDS``.
        """
        deadline = self._query_deadline()
        cursor = self._conn.cursor()
        try:
            metadata = cursor.describe(f"SELECT * FROM ({base_query}) AS _src")
        except Exception as exc:
            if deadline is not None and getattr(exc, "errno", None) in _CANCELLED_ERRNOS:
                raise self._timeout_error(deadline, exc) from exc
            raise
        finally:
            self._close_cursor(cursor)
        columns: list[ColumnInfo] = []
        for meta in metadata or []:
            driver_name = field_type_name(meta.type_code)
            columns.append(
                ColumnInfo(
                    name=str(meta.name),
                    type_name=type_name_of(driver_name, meta.precision, meta.scale),
                    is_nullable=bool(meta.is_nullable) if meta.is_nullable is not None else True,
                )
            )
        return self._remember_columns(base_query, columns)

    def _schemas_in_scope(self) -> list[str]:
        ordered = [self._schema]
        ordered.extend(sorted({s for s in self._schema_allowlist if s != self._schema}))
        return ordered

    def _schema_rows(self) -> list[tuple[object, ...]]:
        if not self._database:
            raise WarehouseCapabilityError("Snowflake: no database configured")
        return self._information_schema_rows(
            f"{object_name(self._database)}.INFORMATION_SCHEMA.COLUMNS",
            [_schema_key(schema) for schema in self._schemas_in_scope()],
            _schema_key(self._schema),
        )
