from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Literal

from pydantic import (
    BaseModel,
    Field,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from tripl.core.adapters.settings import (
    SSLKEY_STORAGE_KEY,
    AthenaSettings,
    BigQuerySettings,
    ClickHouseSettings,
    DatabricksAuthType,
    DatabricksSettings,
    DemoSettings,
    PostgresSettings,
    PostgresSslMode,
    SnowflakeAuthType,
    SnowflakeSettings,
    TrinoHttpScheme,
    TrinoSettings,
    _ConnectionSettingsBase,
)
from tripl.models.data_source import DBType, TestStatus
from tripl.schemas.integers import INT32_MAX
from tripl.schemas.not_null_update import reject_explicit_nulls

# ClickHouse JSON path *discovery* (preview) mode. "dynamic" enumerates only the
# important typed subcolumn paths (JSONDynamicPaths, fast); "all" enumerates every
# path (JSONAllPaths). NULL means "use the connection default" (dynamic).
JsonPathDiscovery = Literal["all", "dynamic"]

# Bare hostname / IPv4 / bracketed IPv6 characters. Format-only guard: we do NOT
# block private/loopback addresses here on purpose — data sources legitimately
# point at private DBs (RFC1918 / VPC) and localhost. This only rejects values
# that are clearly not a host (a full URL, a path, or embedded whitespace).
_HOST_FORMAT_RE = re.compile(r"^[A-Za-z0-9._:\-\[\]]+$")


def _validate_host_format(value: str | None) -> str | None:
    if value is None:
        return value
    trimmed = value.strip()
    if "://" in trimmed or "/" in trimmed or any(ch.isspace() for ch in trimmed):
        raise ValueError(
            "host must be a bare hostname or IP address (no scheme, path, or whitespace)"
        )
    if not _HOST_FORMAT_RE.match(trimmed):
        raise ValueError("host contains invalid characters")
    return trimmed


# OpenAPI union for request bodies. Incoming dicts are validated against one
# warehouse model by ``_request_settings`` instead of the union so errors stay
# concise. The service then verifies the parsed settings match the row's db_type.
ConnectionSettings = (
    ClickHouseSettings
    | PostgresSettings
    | BigQuerySettings
    | DatabricksSettings
    | SnowflakeSettings
    | TrinoSettings
    | AthenaSettings
    | DemoSettings
)

CONNECTION_SETTINGS_MODELS: dict[str, type[_ConnectionSettingsBase]] = {
    DBType.clickhouse.value: ClickHouseSettings,
    DBType.postgres.value: PostgresSettings,
    # Same libpq connection (TLS material, search_path) as PostgreSQL.
    DBType.greenplum.value: PostgresSettings,
    DBType.redshift.value: PostgresSettings,
    DBType.bigquery.value: BigQuerySettings,
    DBType.databricks.value: DatabricksSettings,
    DBType.snowflake.value: SnowflakeSettings,
    DBType.trino.value: TrinoSettings,
    DBType.athena.value: AthenaSettings,
    DBType.synthetic.value: DemoSettings,
    DBType.demo.value: DemoSettings,
}

# Every setting name known to *some* warehouse. Used to tell "you sent a setting
# that does not apply to this warehouse" apart from "you sent a typo".
_ALL_SETTING_NAMES: frozenset[str] = frozenset(
    name for model in CONNECTION_SETTINGS_MODELS.values() for name in model.model_fields
)


class ConnectionSettingsError(ValueError):
    """Raised when connection settings are unknown, inapplicable, or malformed."""


def settings_model_for(db_type: str) -> type[_ConnectionSettingsBase]:
    model = CONNECTION_SETTINGS_MODELS.get(str(db_type))
    if model is None:
        raise ConnectionSettingsError(f"Unsupported db_type: {db_type}")
    return model


def parse_connection_settings(
    db_type: str, raw: Mapping[str, object] | None
) -> _ConnectionSettingsBase | None:
    """Validate ``raw`` against the settings model for ``db_type``.

    Raises :class:`ConnectionSettingsError` with an operator-readable message —
    settings that do not apply to this warehouse are rejected, never ignored.
    """
    if raw is None:
        return None
    model = settings_model_for(db_type)
    try:
        return model.model_validate(dict(raw))
    except ValidationError as exc:
        raise ConnectionSettingsError(_explain(db_type, model, exc)) from exc


# Each settings model once, in declaration order, with the first db_type that
# uses it (PostgreSQL's settings serve Greenplum and Redshift too).
_DB_TYPE_OF_MODEL: dict[type[_ConnectionSettingsBase], str] = {
    model: next(db_type for db_type, other in CONNECTION_SETTINGS_MODELS.items() if other is model)
    for model in CONNECTION_SETTINGS_MODELS.values()
}


def infer_connection_settings(raw: Mapping[str, object]) -> _ConnectionSettingsBase:
    """Validate ``raw`` when a request omits ``db_type`` (such as a PATCH).

    Matches models whose fields are a superset of ``raw``'s keys, returning the
    first that validates or raising the error from the closest match. The
    service checks the result against the stored row's ``db_type`` afterwards.
    """
    keys = set(raw)
    candidates = [model for model in _DB_TYPE_OF_MODEL if keys <= set(model.model_fields)]
    if not candidates:
        unknown = sorted(keys - _ALL_SETTING_NAMES)
        if unknown:
            raise ConnectionSettingsError(
                f"Invalid connection settings — unknown connection settings: {', '.join(unknown)}"
            )
        raise ConnectionSettingsError(
            f"Invalid connection settings — no one warehouse takes all of {', '.join(sorted(keys))}"
        )
    failures: list[tuple[type[_ConnectionSettingsBase], ValidationError]] = []
    for model in candidates:
        try:
            return model.model_validate(dict(raw))
        except ValidationError as exc:
            failures.append((model, exc))
    closest, error = min(failures, key=lambda failure: failure[1].error_count())
    raise ConnectionSettingsError(_explain(_DB_TYPE_OF_MODEL[closest], closest, error)) from error


def _request_settings(
    value: object, handler: ValidatorFunctionWrapHandler, db_type: object
) -> object:
    """``connection_settings`` of a request body, validated for one warehouse.

    ``db_type`` is the request's own, when it carries a valid one. A refusal is
    one error at ``connection_settings`` that says what is wrong, never the
    union's error for every member.
    """
    if value is None or isinstance(value, _ConnectionSettingsBase):
        # Nothing sent, or a settings model built in Python: the union's own check.
        return handler(value)
    if not isinstance(value, Mapping):
        raise PydanticCustomError(
            "connection_settings", "connection_settings must be an object of settings"
        )
    try:
        if isinstance(db_type, DBType):
            return parse_connection_settings(db_type.value, value)
        return infer_connection_settings(value)
    except ConnectionSettingsError as exc:
        # The reason travels in the context, so braces in it are never read as
        # template fields.
        raise PydanticCustomError("connection_settings", "{reason}", {"reason": str(exc)}) from exc


def _explain(db_type: str, model: type[_ConnectionSettingsBase], exc: ValidationError) -> str:
    """Turn a pydantic ValidationError into one clear sentence for the operator."""
    inapplicable: list[str] = []
    unknown: list[str] = []
    other: list[str] = []
    for error in exc.errors():
        field = ".".join(str(part) for part in error["loc"]) or "connection_settings"
        if error["type"] == "extra_forbidden":
            (inapplicable if field in _ALL_SETTING_NAMES else unknown).append(field)
        elif error["type"] == "value_error" and "error" in error.get("ctx", {}):
            # A settings validator's own message, which names its setting
            # already, without pydantic's "Value error, " in front.
            other.append(str(error["ctx"]["error"]))
        else:
            other.append(f"{field}: {error['msg']}")

    parts: list[str] = []
    if inapplicable:
        applicable = ", ".join(model.model_fields) or "none"
        parts.append(
            f"{', '.join(sorted(inapplicable))} "
            f"{'is' if len(inapplicable) == 1 else 'are'} not a connection setting for a "
            f"{db_type} data source (applicable settings: {applicable})"
        )
    if unknown:
        parts.append(f"unknown connection settings: {', '.join(sorted(unknown))}")
    parts.extend(other)
    return "Invalid connection settings — " + "; ".join(parts)


class ConnectionSettingsResponse(BaseModel):
    """Read side of the connection settings: the union, flattened, secrets removed.

    Applicability is enforced on write, so the response can be one flat object;
    only the fields that apply to the source's ``db_type`` are ever populated.
    """

    # BigQuery
    location: str | None = None
    maximum_bytes_billed: int | None = None
    dataset_allowlist: list[str] | None = None
    # PostgreSQL
    sslmode: PostgresSslMode | None = None
    sslrootcert: str | None = None
    sslcert: str | None = None
    search_path: str | None = None
    # Databricks (``auth_type``, ``schema_name`` and ``schema_allowlist`` are
    # Snowflake's too; ``schema_name`` and ``schema_allowlist`` Trino's, and
    # ``schema_allowlist`` Athena's)
    http_path: str | None = None
    auth_type: DatabricksAuthType | SnowflakeAuthType | None = None
    schema_name: str | None = None
    schema_allowlist: list[str] | None = None
    # Snowflake
    warehouse: str | None = None
    role: str | None = None
    # Trino
    http_scheme: TrinoHttpScheme | None = None
    # Athena
    work_group: str | None = None
    s3_output_location: str | None = None
    catalog_name: str | None = None
    # The private key itself is never returned — only whether one is stored.
    sslkey_set: bool = False


_RESPONSE_FIELDS = frozenset(ConnectionSettingsResponse.model_fields) - {"sslkey_set"}


def connection_settings_response(stored: Mapping[str, object] | None) -> ConnectionSettingsResponse:
    """Build the public view of a stored settings blob.

    Lenient by design: a GET must never 500 on a legacy or hand-edited row, so
    unrecognized storage keys are dropped here (writes are what validate).
    """
    if not stored:
        return ConnectionSettingsResponse()
    known = {key: value for key, value in stored.items() if key in _RESPONSE_FIELDS}
    return ConnectionSettingsResponse.model_validate(
        {**known, "sslkey_set": bool(stored.get(SSLKEY_STORAGE_KEY))}
    )


class DataSourceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    db_type: DBType
    host: str = Field(min_length=1, max_length=500)
    port: int = Field(default=8123, ge=1, le=65535)
    database_name: str = Field(min_length=1, max_length=255)
    # Matches ``data_sources.username`` (``String(255)``). ``password`` is stored
    # encrypted in a ``Text`` column and has no length cap here.
    username: str = Field("", max_length=255)
    password: str = ""
    # Matches ``data_sources.timeout_seconds`` (32-bit integer).
    timeout_seconds: int | None = Field(None, ge=1, le=INT32_MAX)
    json_path_discovery: JsonPathDiscovery | None = None
    connection_settings: ConnectionSettings | None = None

    @field_validator("host")
    @classmethod
    def _check_host(cls, value: str) -> str:
        validated = _validate_host_format(value)
        assert validated is not None  # host is required on create
        return validated

    @field_validator("connection_settings", mode="wrap")
    @classmethod
    def _check_connection_settings(
        cls, value: object, handler: ValidatorFunctionWrapHandler, info: ValidationInfo
    ) -> object:
        # ``db_type`` is declared first, so it is in ``info.data`` when it is valid.
        return _request_settings(value, handler, info.data.get("db_type"))


# NOT NULL columns on ``DataSource`` where explicit ``null`` in PATCH must 422
# (see ``schemas/not_null_update``). ``password`` null leaves the secret intact,
# ``connection_settings`` null clears the blob, and ``timeout_seconds`` /
# ``json_path_discovery`` null resets to connection defaults.
_DATA_SOURCE_NOT_NULL_UPDATE_FIELDS = frozenset(
    {"name", "db_type", "host", "port", "database_name", "username"}
)


class DataSourceUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=255)
    db_type: DBType | None = None
    host: str | None = Field(None, min_length=1, max_length=500)
    port: int | None = Field(None, ge=1, le=65535)
    database_name: str | None = Field(None, min_length=1, max_length=255)
    # Same bound as on create: the PATCH writes the same column.
    username: str | None = Field(None, max_length=255)
    password: str | None = None
    timeout_seconds: int | None = Field(None, ge=1, le=INT32_MAX)
    json_path_discovery: JsonPathDiscovery | None = None
    # Replaces the stored settings wholesale (a field left out is cleared), with
    # one exception: an omitted ``sslkey`` keeps the stored key, exactly like an
    # omitted password. Send ``"sslkey": ""`` to clear it.
    connection_settings: ConnectionSettings | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_explicit_nulls(cls, data: object) -> object:
        return reject_explicit_nulls(data, _DATA_SOURCE_NOT_NULL_UPDATE_FIELDS)

    @field_validator("host")
    @classmethod
    def _check_host(cls, value: str | None) -> str | None:
        return _validate_host_format(value)

    @field_validator("connection_settings", mode="wrap")
    @classmethod
    def _check_connection_settings(
        cls, value: object, handler: ValidatorFunctionWrapHandler, info: ValidationInfo
    ) -> object:
        # A PATCH usually leaves ``db_type`` out: then the keys sent say which
        # warehouse the settings are for (``infer_connection_settings``).
        return _request_settings(value, handler, info.data.get("db_type"))


# "Used by" links listed per source; past this the card says "and N more".
DATA_SOURCE_SCAN_REFS_LIMIT = 20


class DataSourceScanRef(BaseModel):
    """One scan reading a data source, enough to link to it."""

    id: uuid.UUID
    name: str
    project_slug: str
    project_name: str


class DataSourceResponse(BaseModel):
    id: uuid.UUID
    # Ownership scope: None = workspace-global source (shared across projects); a
    # non-None owner scopes it to one project (e.g. a demo's source).
    # Exposed so project surfaces can filter out sources owned by other projects.
    # A source bound to a project the caller is not a member of is never
    # returned: it is left out of the list and 404s on direct read.
    project_id: uuid.UUID | None = None
    name: str
    db_type: DBType
    # True when this is a local, in-memory synthetic warehouse (demo data). The
    # UI uses it to badge the source as synthetic rather than a real connection.
    is_synthetic: bool
    # A demo-warehouse source (db_type ``demo``): which engine serves it, the
    # PostgreSQL warehouse or the in-memory one; ``None`` for every other source,
    # and until this process has read the warehouse's status once.
    demo_engine: Literal["postgres", "memory"] | None = None
    host: str
    port: int
    database_name: str
    username: str
    password_set: bool
    timeout_seconds: int | None = None
    json_path_discovery: JsonPathDiscovery | None = None
    connection_settings: ConnectionSettingsResponse
    last_test_at: datetime | None
    last_test_status: TestStatus | None
    last_test_message: str | None
    created_at: datetime
    updated_at: datetime

    # Dependent scans and runs deleted on cascade, scoped to the caller's
    # visible projects (all organization projects for org owners and admins).
    # Computed per request rather than cached with the source list.
    scan_count: int = 0
    scan_run_count: int = 0
    # Latest completed scan across the same visible scans, or ``None``.
    last_successful_scan_at: datetime | None = None
    # Visible scans reading this source, capped at ``DATA_SOURCE_SCAN_REFS_LIMIT``
    # while ``scan_count`` holds the full total.
    scans: list[DataSourceScanRef] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class DataSourceTestResponse(BaseModel):
    success: bool
    message: str
    tested_at: datetime
    data_source: DataSourceResponse


class DataSourceConnectionTest(DataSourceCreate):
    """Unsaved data-source configuration to test before creating it.

    Validated like ``DataSourceCreate`` with ``name`` optional. All credentials
    must be supplied in the request; nothing is read from or written to storage.
    """

    name: str = Field("", max_length=255)


class DataSourceConnectionTestResponse(BaseModel):
    success: bool
    message: str
    tested_at: datetime
