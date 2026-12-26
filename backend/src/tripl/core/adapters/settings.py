"""Typed, per-warehouse connection settings models and defaults.

These used to ride in an untyped ``extra_params`` dict: unvalidated, invisible
in the UI, and silently ignored by the adapter factory for everything except
BigQuery's ``location``. They are now a strict Pydantic model per warehouse.

Storage: still the existing ``data_sources.extra_params`` JSON column (no
migration). What changes is that its contents are validated against the model
for the row's ``db_type`` on every write, so a setting that does not apply to
the warehouse is REJECTED (422) instead of being silently persisted and
dropped. ``extra="forbid"`` on every model turns an unknown key into an error
too.

Secrets: ``PostgresSettings.sslkey`` is a private key. It is a ``SecretStr``
(so it can never be echoed by a ``model_dump``/audit payload), is stored
Fernet-encrypted under the ``sslkey_encrypted`` storage key exactly like
``password_encrypted``, and is never part of a response model — the response
only carries ``sslkey_set: bool``.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

# How many extra schemas one schema browse may span, for every warehouse whose
# browse is one ``information_schema`` statement whatever the count (Databricks,
# Snowflake, Trino, Athena): it bounds the IN list and the autocomplete payload,
# not a number of billed jobs. BigQuery's dataset allowlist has a bound of its
# own, because each of its datasets is a billed catalog job.
MAX_SCHEMA_ALLOWLIST = 50


class _ConnectionSettingsBase(BaseModel):
    # The whole point: an unknown key is an error, not a silently stored no-op.
    model_config = ConfigDict(extra="forbid")


def object_name(
    value: str | None, *, pattern: re.Pattern[str], label: str, kind: str
) -> str | None:
    """``value`` trimmed, or None when it is empty.

    Raises ``ValueError`` when it does not match ``pattern``. The message names
    the setting itself ("schema_name 'a.b' is not a valid schema name"), because
    ``data_source._explain`` quotes a validator's message as it is.
    """
    if value is None:
        return None
    trimmed = value.strip()
    if not trimmed:
        return None
    if not pattern.match(trimmed):
        raise ValueError(f"{label} {trimmed!r} is not a valid {kind}")
    return trimmed


def object_name_list(
    values: list[str] | None,
    *,
    pattern: re.Pattern[str],
    label: str,
    kind: str,
    limit: int,
    too_many: str | None = None,
) -> list[str] | None:
    """An allowlist of names, each checked like :func:`object_name`.

    Blank entries are skipped and repeats dropped before the ``limit`` is
    applied; None when nothing is left. ``too_many`` replaces the default
    overflow message when the limit needs its reason told.
    """
    if values is None:
        return None
    cleaned: list[str] = []
    for raw in values:
        name = object_name(raw, pattern=pattern, label=f"{label} entry", kind=kind)
        if name is not None and name not in cleaned:
            cleaned.append(name)
    if len(cleaned) > limit:
        raise ValueError(too_many or f"{label} accepts at most {limit} schemas")
    return cleaned or None


# psql's sslmode ladder. Unset (None) is resolved host-aware by the adapter:
# "require" for remote hosts, "prefer" for localhost (see adapters/postgres.py
# _resolve_sslmode), while explicit modes are passed through as chosen.
PostgresSslMode = Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"]

# Storage key for the Fernet-encrypted PostgreSQL client private key. Never the
# plaintext ``sslkey``: the ciphertext is what lands in the JSON column.
SSLKEY_STORAGE_KEY = "sslkey_encrypted"

# Server-side defaults. They deliberately differ per db_type — a BigQuery source
# needs a cost ceiling, a PostgreSQL source needs a TLS posture, and neither is
# meaningful for the other.
DEFAULT_TIMEOUT_SECONDS = 300
# ~100 GiB. A single scan/metric query that would bill more than this is refused
# by BigQuery before it runs, so a stray cross join cannot quietly burn a budget.
DEFAULT_BIGQUERY_MAXIMUM_BYTES_BILLED = 100 * 1024**3

# How many datasets ONE BigQuery schema browse may span. Each dataset costs its own
# billed catalog job (``INFORMATION_SCHEMA.COLUMNS`` is dataset-qualified), so the
# browse is bounded; ``core.adapters.bigquery._schema_datasets`` enforces it by
# truncating. The number is declared here, next to the write path that accepts the
# allowlist, because the two were separate literals (50 here, 20 there) and a save
# path that accepts a list the read path then silently drops is a defect
# once filed: the operator configured 50 datasets, 30 never appeared, and
# nothing said so.
MAX_SCHEMA_DATASETS = 20

# Databricks authentication: a personal access token, or a service principal's
# OAuth client ID (``username``) and secret (``password``) exchanged for a token.
DatabricksAuthType = Literal["pat", "oauth_m2m"]

# Snowflake authentication: the user's password, or key-pair sign-in with the
# user's PEM private key in the ``password`` slot.
SnowflakeAuthType = Literal["password", "key_pair"]

# Trino: the coordinator's scheme. HTTPS is the default and the only scheme a
# password is ever sent over; plain HTTP is for an unauthenticated local or
# in-cluster coordinator.
TrinoHttpScheme = Literal["https", "http"]

_BQ_LOCATION_RE = re.compile(r"^[A-Za-z0-9-]{2,40}$")
# A SQL warehouse's HTTP path (``/sql/1.0/warehouses/<id>``), or a cluster's
# (``/sql/protocolv1/o/<org>/<cluster>``). Path characters only: no scheme, host,
# whitespace or quote can ride in it.
_DBX_HTTP_PATH_RE = re.compile(r"^/[A-Za-z0-9_\-./?=&]{1,499}$")
# A Unity Catalog schema name as the browse and the session default accept it.
_DBX_SCHEMA_RE = re.compile(r"^[A-Za-z0-9_-]{1,255}$")
_BQ_DATASET_RE = re.compile(r"^[A-Za-z0-9_]{1,1024}$")
# A Snowflake warehouse, role or schema name. Letters, digits, ``_``, ``$`` and
# ``-``: what an unquoted identifier allows, plus the hyphen an account's own
# object names sometimes carry (sent as data, never spliced into SQL unquoted).
_SF_OBJECT_RE = re.compile(r"^[A-Za-z0-9_$-]{1,255}$")
# A comma-separated list of plain SQL identifiers. Interpolated into
# ``SET search_path`` by the adapter, so anything that is not an identifier list
# (quotes, semicolons, whitespace tricks) must not get through.
_SEARCH_PATH_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*(\s*,\s*[A-Za-z_][A-Za-z0-9_$]*)*$")
# A Trino/Athena catalog, schema (Glue database) or workgroup name. Letters,
# digits, ``_`` and ``-`` (Glue database names and Athena workgroups carry
# hyphens); rendered quoted or as data, never spliced into SQL bare.
_TRINO_OBJECT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,127}$")
# An S3 location for Athena query results: ``s3://bucket/prefix/``.
_S3_URI_RE = re.compile(r"^s3://[a-z0-9][a-z0-9.\-]{1,61}[a-z0-9](/[^\s'\"\\]{0,900})?$")
# One slot short of the browse budget, because the connection's own default dataset
# always takes the first one (``bigquery._schema_datasets`` puts it there and never
# lets the allowlist squeeze it out). Flat rather than conditional on "is a default
# dataset configured": this model is validated standalone by
# ``parse_connection_settings(db_type, raw)``, which never sees the DataSource row
# and therefore cannot know whether ``database_name`` is set. The cost of the flat
# rule is one wasted slot for a source with no default dataset; the benefit is a
# bound that is one sentence long and true wherever it is quoted.
_MAX_DATASET_ALLOWLIST = MAX_SCHEMA_DATASETS - 1


def _require_pem(value: str | None, *, label: str) -> str | None:
    """Certificates/keys are passed as PEM *content*, never as a server path.

    A filesystem path would be both useless (the worker container does not have
    the operator's files) and a directory-traversal foot-gun, so reject anything
    that is not a PEM block outright.
    """
    if value is None:
        return None
    trimmed = value.strip()
    if not trimmed:
        return None
    if not trimmed.startswith("-----BEGIN"):
        raise ValueError(
            f"{label} must be the PEM content itself (starting with '-----BEGIN'), not a file path"
        )
    return trimmed


class ClickHouseSettings(_ConnectionSettingsBase):
    """ClickHouse has no extra connection settings.

    Its two knobs — ``timeout_seconds`` and ``json_path_discovery`` — are
    first-class columns on the data source, not connection settings.
    """


class DemoSettings(_ConnectionSettingsBase):
    """A demo's source has nothing to configure: its connection comes from settings."""


class PostgresSettings(_ConnectionSettingsBase):
    """Typed allowlist of safe PostgreSQL connection options."""

    sslmode: PostgresSslMode | None = None
    sslrootcert: str | None = Field(default=None, max_length=64_000)
    sslcert: str | None = Field(default=None, max_length=64_000)
    # Write-only: a private key. Never returned by the API (see
    # ``ConnectionSettingsResponse.sslkey_set``) and never logged (SecretStr).
    sslkey: SecretStr | None = Field(default=None, max_length=64_000)
    search_path: str | None = Field(default=None, max_length=255)

    @field_validator("sslrootcert")
    @classmethod
    def _check_root_cert(cls, value: str | None) -> str | None:
        return _require_pem(value, label="sslrootcert")

    @field_validator("sslcert")
    @classmethod
    def _check_client_cert(cls, value: str | None) -> str | None:
        return _require_pem(value, label="sslcert")

    @field_validator("sslkey")
    @classmethod
    def _check_client_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        secret = value.get_secret_value()
        # An empty key means "clear the stored key" — see the service.
        if not secret.strip():
            return SecretStr("")
        _require_pem(secret, label="sslkey")
        return value

    @field_validator("search_path")
    @classmethod
    def _check_search_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            return None
        if not _SEARCH_PATH_RE.match(trimmed):
            raise ValueError(
                "search_path must be a comma-separated list of plain schema identifiers"
            )
        return trimmed


class BigQuerySettings(_ConnectionSettingsBase):
    """Typed BigQuery execution controls (location, cost guard, dataset scope)."""

    location: str | None = Field(default=None, max_length=40)
    # Cost guard: BigQuery refuses a job whose dry-run estimate exceeds this.
    maximum_bytes_billed: int | None = Field(default=None, ge=1)
    # Datasets the schema browser may enumerate. Empty/unset = the default
    # dataset only (today's behavior).
    dataset_allowlist: list[str] | None = None

    @field_validator("location")
    @classmethod
    def _check_location(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            return None
        if not _BQ_LOCATION_RE.match(trimmed):
            raise ValueError(
                "location must be a BigQuery region or multi-region, e.g. EU, us-east1"
            )
        return trimmed

    @field_validator("dataset_allowlist")
    @classmethod
    def _check_datasets(cls, value: list[str] | None) -> list[str] | None:
        return object_name_list(
            value,
            pattern=_BQ_DATASET_RE,
            label="dataset_allowlist",
            kind="BigQuery dataset id",
            limit=_MAX_DATASET_ALLOWLIST,
            # The reason travels with the limit: the previous message named a number
            # (50) that the schema browser would never honour, so an operator who
            # trimmed to exactly 50 still lost 30 datasets with no further word.
            too_many=(
                f"dataset_allowlist accepts at most {_MAX_DATASET_ALLOWLIST} datasets — "
                f"a schema browse covers {MAX_SCHEMA_DATASETS} and the connection's "
                "default dataset takes one of them"
            ),
        )


class DatabricksSettings(_ConnectionSettingsBase):
    """Databricks SQL warehouse connection: where the warehouse is, and what to browse.

    ``host`` is the workspace hostname and ``database_name`` the default catalog;
    these are the settings that have no column of their own.
    """

    # Required: without it there is no warehouse to send a statement to.
    http_path: str = Field(min_length=1, max_length=500)
    # Unset reads as "pat".
    auth_type: DatabricksAuthType | None = None
    # The default schema unqualified names resolve in. Unset = "default".
    schema_name: str | None = Field(default=None, max_length=255)
    # Further schemas of the same catalog the schema browser lists.
    schema_allowlist: list[str] | None = None

    @field_validator("http_path")
    @classmethod
    def _check_http_path(cls, value: str) -> str:
        trimmed = value.strip()
        if not _DBX_HTTP_PATH_RE.match(trimmed):
            raise ValueError(
                "http_path must be the warehouse's HTTP path, e.g. /sql/1.0/warehouses/1234abcd"
            )
        return trimmed

    @field_validator("schema_name")
    @classmethod
    def _check_schema_name(cls, value: str | None) -> str | None:
        return object_name(value, pattern=_DBX_SCHEMA_RE, label="schema_name", kind="schema name")

    @field_validator("schema_allowlist")
    @classmethod
    def _check_schemas(cls, value: list[str] | None) -> list[str] | None:
        return object_name_list(
            value,
            pattern=_DBX_SCHEMA_RE,
            label="schema_allowlist",
            kind="schema name",
            limit=MAX_SCHEMA_ALLOWLIST,
        )


def _snowflake_object(value: str | None, *, label: str) -> str | None:
    return object_name(value, pattern=_SF_OBJECT_RE, label=label, kind="Snowflake object name")


class SnowflakeSettings(_ConnectionSettingsBase):
    """Snowflake connection: the virtual warehouse to run on, and what to browse.

    ``host`` is the account identifier, ``database_name`` the database and
    ``username`` the user; these are the settings that have no column of their own.
    """

    # Required: without a warehouse no statement can run.
    warehouse: str = Field(min_length=1, max_length=255)
    # Unset reads as "password".
    auth_type: SnowflakeAuthType | None = None
    # Unset uses the user's default role.
    role: str | None = Field(default=None, max_length=255)
    # The default schema unqualified names resolve in. Unset = PUBLIC.
    schema_name: str | None = Field(default=None, max_length=255)
    # Further schemas of the same database the schema browser lists.
    schema_allowlist: list[str] | None = None

    @field_validator("warehouse")
    @classmethod
    def _check_warehouse(cls, value: str) -> str:
        checked = _snowflake_object(value, label="warehouse")
        if checked is None:
            raise ValueError("warehouse is required")
        return checked

    @field_validator("role")
    @classmethod
    def _check_role(cls, value: str | None) -> str | None:
        return _snowflake_object(value, label="role")

    @field_validator("schema_name")
    @classmethod
    def _check_schema_name(cls, value: str | None) -> str | None:
        return _snowflake_object(value, label="schema_name")

    @field_validator("schema_allowlist")
    @classmethod
    def _check_schemas(cls, value: list[str] | None) -> list[str] | None:
        return object_name_list(
            value,
            pattern=_SF_OBJECT_RE,
            label="schema_allowlist",
            kind="Snowflake object name",
            limit=MAX_SCHEMA_ALLOWLIST,
        )


def _trino_object(value: str | None, *, label: str) -> str | None:
    return object_name(value, pattern=_TRINO_OBJECT_RE, label=label, kind="name")


def _trino_schemas(value: list[str] | None) -> list[str] | None:
    return object_name_list(
        value,
        pattern=_TRINO_OBJECT_RE,
        label="schema_allowlist",
        kind="name",
        limit=MAX_SCHEMA_ALLOWLIST,
    )


class TrinoSettings(_ConnectionSettingsBase):
    """Trino / Starburst coordinator: its scheme, and what to browse.

    ``host`` and ``port`` reach the coordinator, ``database_name`` is the
    catalog and ``username`` the user; these are the settings that have no
    column of their own.
    """

    # Unset reads as "https".
    http_scheme: TrinoHttpScheme | None = None
    # The default schema unqualified names resolve in. Unset = none (every name
    # is schema-qualified, and the browser lists every schema of the catalog).
    schema_name: str | None = Field(default=None, max_length=128)
    # Further schemas of the same catalog the schema browser lists.
    schema_allowlist: list[str] | None = None

    @field_validator("schema_name")
    @classmethod
    def _check_schema_name(cls, value: str | None) -> str | None:
        return _trino_object(value, label="schema_name")

    @field_validator("schema_allowlist")
    @classmethod
    def _check_schemas(cls, value: list[str] | None) -> list[str] | None:
        return _trino_schemas(value)


class AthenaSettings(_ConnectionSettingsBase):
    """Amazon Athena: the workgroup statements run in, where results go, what to browse.

    ``host`` is the AWS region, ``database_name`` the default Glue database,
    ``username`` the access key ID and the secret its secret access key; these
    are the settings that have no column of their own.
    """

    # Unset runs in the account's ``primary`` workgroup.
    work_group: str | None = Field(default=None, max_length=128)
    # Where Athena writes query results. Unset relies on the workgroup's own
    # result location.
    s3_output_location: str | None = Field(default=None, max_length=1024)
    # The data catalog. Unset = AwsDataCatalog (the Glue catalog).
    catalog_name: str | None = Field(default=None, max_length=128)
    # Further Glue databases the schema browser lists.
    schema_allowlist: list[str] | None = None

    @field_validator("work_group")
    @classmethod
    def _check_work_group(cls, value: str | None) -> str | None:
        return _trino_object(value, label="work_group")

    @field_validator("catalog_name")
    @classmethod
    def _check_catalog(cls, value: str | None) -> str | None:
        return _trino_object(value, label="catalog_name")

    @field_validator("s3_output_location")
    @classmethod
    def _check_output(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            return None
        if not _S3_URI_RE.match(trimmed):
            raise ValueError(
                "s3_output_location must be an S3 location, e.g. s3://my-bucket/athena-results/"
            )
        return trimmed

    @field_validator("schema_allowlist")
    @classmethod
    def _check_schemas(cls, value: list[str] | None) -> list[str] | None:
        return _trino_schemas(value)
