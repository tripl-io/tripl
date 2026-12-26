from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from tripl.config import settings
from tripl.core.adapters.base import BaseAdapter
from tripl.core.adapters.errors import WarehouseCapabilityError
from tripl.core.adapters.settings import (
    DEFAULT_BIGQUERY_MAXIMUM_BYTES_BILLED,
    DEFAULT_TIMEOUT_SECONDS,
    SSLKEY_STORAGE_KEY,
    AthenaSettings,
    BigQuerySettings,
    ClickHouseSettings,
    DatabricksSettings,
    PostgresSettings,
    SnowflakeSettings,
    TrinoSettings,
)
from tripl.core.safe_http import PrivateHostError, public_address
from tripl.crypto import decrypt_value
from tripl.models.data_source import DataSource

if TYPE_CHECKING:
    from tripl.core.adapters.postgres import PostgresAdapter

AdapterFactory = Callable[[DataSource, str], BaseAdapter]

_REGISTRY: dict[str, AdapterFactory] = {}
#: Builds every adapter in place of ``_REGISTRY`` when set (see ``set_adapter_factory``).
_adapter_factory: Callable[[DataSource], BaseAdapter] | None = None
#: Each registered type's adapter class, as ``"module.Class"`` (see ``register_adapter``).
_CLASS_PATHS: dict[str, str] = {}

# Fallback connect/query budget when a data source leaves timeout_seconds unset.
# Comfortably under the 55/60-min task time limits so a runaway query is cut off
# by the adapter long before the worker is SIGKILLed.
_DEFAULT_TIMEOUT_SECONDS = DEFAULT_TIMEOUT_SECONDS


def _effective_timeout_seconds(ds: DataSource) -> int:
    timeout = ds.timeout_seconds
    if timeout is None or timeout <= 0:
        return _DEFAULT_TIMEOUT_SECONDS
    return timeout


def _stored_settings(ds: DataSource) -> dict[str, Any]:
    """Return stored connection settings minus ``sslkey_encrypted``.

    Each factory validates this dict against its warehouse settings model so
    unknown or inapplicable options fail loudly instead of being ignored.
    """
    raw = dict(ds.extra_params) if isinstance(ds.extra_params, dict) else {}
    raw.pop(SSLKEY_STORAGE_KEY, None)  # storage-only key; not part of the model
    return raw


def _stored_sslkey(ds: DataSource) -> str | None:
    """Decrypt the PostgreSQL client private key, if one is stored."""
    if not isinstance(ds.extra_params, dict):
        return None
    ciphertext = ds.extra_params.get(SSLKEY_STORAGE_KEY)
    if not isinstance(ciphertext, str) or not ciphertext:
        return None
    return decrypt_value(ciphertext) or None


def register_adapter(db_type: str, factory: AdapterFactory, class_path: str | None = None) -> None:
    """Register a ``db_type`` factory and optional lazy ``"module.Class"`` path.

    Keeping ``class_path`` as a string avoids importing warehouse drivers at
    registration time (see :func:`adapter_class`).
    """
    _REGISTRY[db_type] = factory
    if class_path is not None:
        _CLASS_PATHS[db_type] = class_path


def supported_db_types() -> list[str]:
    return sorted(_REGISTRY.keys())


def set_adapter_factory(factory: Callable[[DataSource], BaseAdapter] | None) -> None:
    """Build every source's adapter with ``factory``; ``None`` restores the registry."""
    global _adapter_factory
    _adapter_factory = factory


def build_adapter(ds: DataSource) -> BaseAdapter:
    if _adapter_factory is not None:
        return _adapter_factory(ds)
    factory = _REGISTRY.get(ds.db_type)
    if factory is None:
        msg = f"Unsupported db_type: {ds.db_type}"
        raise ValueError(msg)
    password = decrypt_value(ds.password_encrypted)
    return factory(ds, password)


def adapter_class(db_type: str) -> type[BaseAdapter]:
    """The adapter class a ``db_type`` source is built with, imported now; nothing connects.

    For work that needs the class and no warehouse: compiling a statement from
    stored column types (:meth:`BaseAdapter.primed`), or reading a class-level
    capability. Raises ``ValueError`` for a type registered without a class.
    """
    class_path = _CLASS_PATHS.get(db_type)
    if class_path is None:
        msg = f"Unsupported db_type: {db_type}"
        raise ValueError(msg)
    module_name, _, class_name = class_path.rpartition(".")
    module = importlib.import_module(f"tripl.core.adapters.{module_name}")
    cls: type[BaseAdapter] = getattr(module, class_name)
    return cls


def vetted_address(ds: DataSource) -> str | None:
    """Resolve and vet ``ds.host`` when ``Settings.public_hosts_only`` is enabled.

    Returns the vetted public IP to dial directly (preventing DNS rebinding
    against internal services or metadata endpoints), or ``None`` when private
    hosts are allowed.
    """
    return _public_or_refuse(ds.host, ds.port)


def _public_or_refuse(hostname: str, port: int) -> str | None:
    """:func:`vetted_address` for any hostname, the ones a factory derives itself included.

    The vetted public address, ``None`` when outbound hosts need not be public,
    and a :class:`WarehouseCapabilityError` when the name resolves privately.
    """
    if not settings.public_hosts_only:
        return None
    try:
        return public_address(hostname, port, field="host")
    except PrivateHostError:
        raise WarehouseCapabilityError(
            "this instance only connects to warehouses on the public internet, "
            "and the host resolves to a private or internal address."
        ) from None


def _build_clickhouse(ds: DataSource, password: str) -> BaseAdapter:
    from tripl.core.adapters.clickhouse import ClickHouseAdapter

    ClickHouseSettings.model_validate(_stored_settings(ds))  # no CH-specific settings today
    timeout = _effective_timeout_seconds(ds)
    # connect_timeout bounds the TCP/handshake; send_receive_timeout bounds the
    # query so a runaway base_query can't run until the task hard time limit.
    kwargs: dict[str, object] = {
        "connect_timeout": timeout,
        "send_receive_timeout": timeout,
    }

    address = vetted_address(ds)
    if address is not None:
        # Connect to the vetted address; TLS still checks the certificate
        # against the name the source was configured with. A redirect would
        # lead to a host that was never vetted, so none is followed.
        kwargs["server_host_name"] = ds.host

    return ClickHouseAdapter(
        host=address or ds.host,
        port=ds.port,
        database=ds.database_name,
        username=ds.username,
        password=password,
        json_path_discovery=ds.json_path_discovery,
        follow_redirects=address is None,
        **kwargs,
    )


def _build_libpq(ds: DataSource, password: str) -> BaseAdapter:
    """A PostgreSQL-protocol adapter: PostgreSQL, Greenplum or Redshift."""
    cls = cast("type[PostgresAdapter]", adapter_class(ds.db_type))
    settings = PostgresSettings.model_validate(_stored_settings(ds))

    return cls(
        host=ds.host,
        # libpq connects to hostaddr and keeps host for TLS verification.
        hostaddr=vetted_address(ds),
        port=ds.port,
        database=ds.database_name,
        username=ds.username,
        password=password,
        timeout_seconds=_effective_timeout_seconds(ds),
        # Pass None through: only the adapter picks the default by host, ``require`` for
        # a remote one and ``prefer`` for localhost. A static ``prefer`` here would let
        # a remote warehouse fall back to plaintext.
        sslmode=settings.sslmode,
        sslrootcert=settings.sslrootcert,
        sslcert=settings.sslcert,
        sslkey=_stored_sslkey(ds),
        search_path=settings.search_path,
    )


def _build_bigquery(ds: DataSource, password: str) -> BaseAdapter:
    from tripl.core.adapters.bigquery import BigQueryAdapter

    settings = BigQuerySettings.model_validate(_stored_settings(ds))

    return BigQueryAdapter(
        host=ds.host,
        database=ds.database_name,
        password=password,
        location=settings.location,
        # Share the data source's timeout budget so a stuck job does not pin a worker.
        timeout_seconds=_effective_timeout_seconds(ds),
        # Cost guard — a query whose dry-run estimate exceeds this is refused by
        # BigQuery before it runs.
        maximum_bytes_billed=(
            settings.maximum_bytes_billed or DEFAULT_BIGQUERY_MAXIMUM_BYTES_BILLED
        ),
        dataset_allowlist=settings.dataset_allowlist,
    )


def _build_databricks(ds: DataSource, password: str) -> BaseAdapter:
    from tripl.core.adapters.databricks import DatabricksAdapter
    from tripl.core.adapters.databricks_auth import check_workspace_host

    settings = DatabricksSettings.model_validate(_stored_settings(ds))
    # The outbound rule. The connector resolves the hostname again itself, so under
    # ``public_hosts_only`` the name must be on a Databricks domain, which a tenant
    # cannot rebind, and the address check refuses one that resolves privately.
    check_workspace_host(ds.host)
    vetted_address(ds)

    return DatabricksAdapter(
        host=ds.host,
        database=ds.database_name,
        username=ds.username,
        password=password,
        http_path=settings.http_path,
        auth_type=settings.auth_type or "pat",
        schema=settings.schema_name,
        schema_allowlist=settings.schema_allowlist,
        timeout_seconds=_effective_timeout_seconds(ds),
    )


def _build_snowflake(ds: DataSource, password: str) -> BaseAdapter:
    from tripl.core.adapters.snowflake import SnowflakeAdapter
    from tripl.core.adapters.snowflake_sql import resolve_host

    settings = SnowflakeSettings.model_validate(_stored_settings(ds))
    # The outbound rule. The connector resolves the hostname again itself, so
    # ``resolve_host`` allows only Snowflake's own domains, which a tenant cannot
    # rebind. Under ``public_hosts_only`` the address check also refuses a name that
    # resolves privately, as a PrivateLink account does.
    target = resolve_host(ds.host)
    _public_or_refuse(target.hostname, 443)

    return SnowflakeAdapter(
        host=target.hostname,
        database=ds.database_name,
        username=ds.username,
        password=password,
        account=target.account,
        warehouse=settings.warehouse,
        auth_type=settings.auth_type or "password",
        role=settings.role,
        schema=settings.schema_name,
        schema_allowlist=settings.schema_allowlist,
        timeout_seconds=_effective_timeout_seconds(ds),
    )


def _build_trino(ds: DataSource, password: str) -> BaseAdapter:
    from tripl.core.adapters.trino import TrinoAdapter

    settings = TrinoSettings.model_validate(_stored_settings(ds))
    # The outbound rule. A coordinator can live on any domain, so no domain check
    # applies. A vetted address is pinned instead: every request and result page dials
    # it, ``ds.host`` is kept for TLS, and any other host is refused.
    return TrinoAdapter(
        host=ds.host,
        port=ds.port,
        database=ds.database_name,
        username=ds.username,
        password=password,
        http_scheme=settings.http_scheme or "https",
        schema=settings.schema_name,
        schema_allowlist=settings.schema_allowlist,
        timeout_seconds=_effective_timeout_seconds(ds),
        address=vetted_address(ds),
    )


def _build_athena(ds: DataSource, password: str) -> BaseAdapter:
    from tripl.core.adapters.athena import AthenaAdapter
    from tripl.core.adapters.athena_sql import resolve_endpoint

    settings = AthenaSettings.model_validate(_stored_settings(ds))
    # The outbound rule, as for Snowflake: the host field only ever resolves to
    # ``athena.<region>.amazonaws.com``, the name boto3 itself derives from the
    # region, and the address check refuses one that resolves privately.
    endpoint = resolve_endpoint(ds.host)
    _public_or_refuse(endpoint.hostname, 443)

    return AthenaAdapter(
        database=ds.database_name,
        username=ds.username,
        password=password,
        region=endpoint.region,
        work_group=settings.work_group,
        s3_output_location=settings.s3_output_location,
        catalog=settings.catalog_name,
        schema_allowlist=settings.schema_allowlist,
        timeout_seconds=_effective_timeout_seconds(ds),
    )


def _refuse_synthetic(ds: DataSource, password: str) -> BaseAdapter:
    # A demo built before the demo warehouse stays readable, but nothing serves
    # its source any more: every path that would query it says what to do.
    raise WarehouseCapabilityError(
        "This demo was built by an older version of tripl and its sample data source "
        "no longer exists. Reset the demo to rebuild it."
    )


def _build_demo(ds: DataSource, password: str) -> BaseAdapter:
    # Take connection parameters from settings, never from this row: no address check
    # runs here, so a host a user can edit would bypass ``vetted_address``.
    # The engine is PostgreSQL when ready, else in-memory. The registered class is
    # DemoPostgresAdapter because ``multi_aggregate_sql`` compiles with it.
    from tripl.core.demo_warehouse.engine import build_demo_adapter

    return build_demo_adapter(timeout_seconds=_effective_timeout_seconds(ds))


register_adapter("clickhouse", _build_clickhouse, "clickhouse.ClickHouseAdapter")
register_adapter("postgres", _build_libpq, "postgres.PostgresAdapter")
register_adapter("greenplum", _build_libpq, "greenplum.GreenplumAdapter")
register_adapter("redshift", _build_libpq, "redshift.RedshiftAdapter")
register_adapter("bigquery", _build_bigquery, "bigquery.BigQueryAdapter")
register_adapter("databricks", _build_databricks, "databricks.DatabricksAdapter")
register_adapter("snowflake", _build_snowflake, "snowflake.SnowflakeAdapter")
register_adapter("trino", _build_trino, "trino.TrinoAdapter")
register_adapter("athena", _build_athena, "athena.AthenaAdapter")
register_adapter("synthetic", _refuse_synthetic)
register_adapter("demo", _build_demo, "demo_postgres.DemoPostgresAdapter")
