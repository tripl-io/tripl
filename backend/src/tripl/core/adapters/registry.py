from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from tripl.core.adapters.base import BaseAdapter
from tripl.crypto import decrypt_value
from tripl.models.data_source import DataSource

if TYPE_CHECKING:
    from tripl.core.adapters.postgres import PostgresAdapter
from tripl.schemas.data_source import (
    DEFAULT_BIGQUERY_MAXIMUM_BYTES_BILLED,
    DEFAULT_TIMEOUT_SECONDS,
    SSLKEY_STORAGE_KEY,
    BigQuerySettings,
    ClickHouseSettings,
    DatabricksSettings,
    PostgresSettings,
    SnowflakeSettings,
)
from tripl.schemas.trino_settings import AthenaSettings, TrinoSettings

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
    """The raw connection settings stored for this source, minus the secret.

    Each factory below validates this against its own settings model, so a
    setting that does not belong to the warehouse fails the adapter build loudly
    (surfacing as a connection error) instead of being silently ignored — which
    is exactly what PostgreSQL's stored ``extra_params`` used to do.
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
    """Register how a ``db_type`` source connects, and which adapter class it builds.

    ``class_path`` is that class as ``"module.Class"`` under ``tripl.core.adapters``
    (see :func:`adapter_class`). It is named rather than imported, the way each
    factory imports its class only when it runs: an adapter module imports its
    warehouse driver, and registering every type must load none of them.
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
    """The address to connect to, after the host is checked; None when unchecked.

    When outbound hosts must be public (``Settings.public_hosts_only``: set, or
    a hosted instance) the host an organization typed must be public: a
    warehouse connection is outbound traffic like a webhook, and a private one
    would let a tenant read the instance's own database or cache (or a
    cloud metadata endpoint) through scans. The name is resolved here, every
    address it gives is vetted, and the driver connects to the vetted one, so a
    short-TTL name cannot answer publicly for the check and privately for the
    connection. Without that setting an operator may point at an internal
    warehouse on purpose.
    """
    return _public_or_refuse(ds.host, ds.port)


def _public_or_refuse(hostname: str, port: int) -> str | None:
    """:func:`vetted_address` for any hostname, the ones a factory derives itself included.

    The vetted public address, ``None`` when outbound hosts need not be public,
    and a :class:`WarehouseCapabilityError` when the name resolves privately.
    """
    from tripl.config import settings
    from tripl.core.adapters.errors import WarehouseCapabilityError
    from tripl.services.safe_http import PrivateHostError, public_address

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


def _build_postgres(ds: DataSource, password: str) -> BaseAdapter:
    from tripl.core.adapters.postgres import PostgresAdapter

    return _build_libpq(PostgresAdapter, ds, password)


def _build_greenplum(ds: DataSource, password: str) -> BaseAdapter:
    from tripl.core.adapters.greenplum import GreenplumAdapter

    return _build_libpq(GreenplumAdapter, ds, password)


def _build_redshift(ds: DataSource, password: str) -> BaseAdapter:
    from tripl.core.adapters.redshift import RedshiftAdapter

    return _build_libpq(RedshiftAdapter, ds, password)


def _build_libpq(
    adapter_class: type[PostgresAdapter], ds: DataSource, password: str
) -> BaseAdapter:
    """A PostgreSQL-protocol adapter: PostgreSQL, Greenplum or Redshift."""
    settings = PostgresSettings.model_validate(_stored_settings(ds))

    return adapter_class(
        host=ds.host,
        # libpq connects to hostaddr and keeps host for TLS verification.
        hostaddr=vetted_address(ds),
        port=ds.port,
        database=ds.database_name,
        username=ds.username,
        password=password,
        timeout_seconds=_effective_timeout_seconds(ds),
        # Pass None through when the source pins no mode: the default is *host-aware*
        # (remote -> `require`, localhost -> `prefer`), and only the adapter knows the
        # host. Substituting a static default here made PostgresAdapter's `require`
        # branch unreachable, so every remote warehouse silently fell back to `prefer`
        # — which negotiates TLS if offered and quietly accepts PLAINTEXT if not.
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
        port=ds.port,
        database=ds.database_name,
        username=ds.username,
        password=password,
        location=settings.location,
        # BigQuery used to get no deadline at all: a stuck job could hold a worker
        # until the task hard time limit. It now shares the data source's budget.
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
    # The outbound rule, in two halves. The address check is the one every
    # warehouse gets, but its answer cannot be handed to the driver: the
    # connector opens its own urllib3 pools from the hostname, with no hook for
    # an address to dial while keeping the TLS name, so it resolves the name
    # again. The domain check is what makes that second lookup trustworthy — see
    # ``check_workspace_host``.
    check_workspace_host(ds.host)
    vetted_address(ds)

    return DatabricksAdapter(
        host=ds.host,
        port=443,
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
    # The outbound rule. ``resolve_host`` turns whatever the host field holds into
    # a ``*.snowflakecomputing.com`` name, so the driver can only ever reach a name
    # Snowflake's DNS answers for (the half Databricks gets from
    # ``check_workspace_host``); the address check then refuses one that resolves
    # privately, which is what a PrivateLink account does. Like the Databricks
    # driver, the connector opens its own connection pools from the hostname.
    target = resolve_host(ds.host)
    _public_or_refuse(target.hostname, 443)

    return SnowflakeAdapter(
        host=target.hostname,
        port=443,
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
    # The outbound rule. A coordinator can live on any domain, so there is no
    # domain check to lean on (as Snowflake and Databricks do); instead the
    # vetted address is pinned: ``TrinoAdapter`` sends every request, every
    # result page included, to that address, keeps the configured name for TLS,
    # and refuses any other host, so a rebinding name cannot redirect it.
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
        host=endpoint.hostname,
        port=443,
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


def _build_synthetic(ds: DataSource, password: str) -> BaseAdapter:
    # The synthetic warehouse is local and in-memory: host/port/credentials are
    # ignored entirely (no socket is ever opened). A per-source seed derived from
    # the DataSource id keeps each demo project's data stable-but-distinct. A
    # demo's source also names its seeded spike and its traffic model, so the
    # newest hours a scheduled collection re-reads are the ones the demo stored.
    from tripl.core.adapters.synthetic import SyntheticAdapter, _digest_int, stored_spike
    from tripl.core.adapters.synthetic_traffic import stored_traffic

    seed = _digest_int("synthetic", str(ds.id)) % (2**31)
    return SyntheticAdapter(
        seed=seed,
        timeout_seconds=_effective_timeout_seconds(ds),
        spike=stored_spike(ds.extra_params),
        traffic=stored_traffic(ds.extra_params),
    )


def _build_demo(ds: DataSource, password: str) -> BaseAdapter:
    # The demo warehouse: every connection parameter comes from settings, never
    # from this row (its host/port/credentials are ignored), so nothing a user
    # can edit reaches a connection the private-address guard does not vet. The
    # engine is the PostgreSQL warehouse when it is ready, else the in-memory
    # engine over the same rows. The class named below is the PostgreSQL one:
    # it is what compiles a disclosed statement (multi_aggregate_sql).
    from tripl.core.demo_warehouse.engine import build_demo_adapter

    return build_demo_adapter(timeout_seconds=_effective_timeout_seconds(ds))


register_adapter("clickhouse", _build_clickhouse, "clickhouse.ClickHouseAdapter")
register_adapter("postgres", _build_postgres, "postgres.PostgresAdapter")
register_adapter("greenplum", _build_greenplum, "greenplum.GreenplumAdapter")
register_adapter("redshift", _build_redshift, "redshift.RedshiftAdapter")
register_adapter("bigquery", _build_bigquery, "bigquery.BigQueryAdapter")
register_adapter("databricks", _build_databricks, "databricks.DatabricksAdapter")
register_adapter("snowflake", _build_snowflake, "snowflake.SnowflakeAdapter")
register_adapter("trino", _build_trino, "trino.TrinoAdapter")
register_adapter("athena", _build_athena, "athena.AthenaAdapter")
register_adapter("synthetic", _build_synthetic, "synthetic.SyntheticAdapter")
register_adapter("demo", _build_demo, "demo_postgres.DemoPostgresAdapter")
