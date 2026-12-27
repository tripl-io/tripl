"""Greenplum (6 and 7) and forks (Cloudberry, Greengage, WarehousePG).

Greenplum 6 is based on PostgreSQL 9.4 and Greenplum 7 on PostgreSQL 12, so
``jsonb``, ``LATERAL`` and ``FILTER`` work as in ``PostgresAdapter``.
``GROUPING SETS`` works on 6 as a Greenplum extension. ``date_bin`` needs
PostgreSQL 14, so buckets use ``epoch_bucket_expression`` instead.

Greenplum 6 has no regex lookbehind. ``_probe_contract_regex`` fails on such a
pattern, and that one contract is skipped.
"""

from __future__ import annotations

from typing import override

from tripl.core.adapters.postgres import (
    _SYSTEM_SCHEMAS,
    PostgresAdapter,
    _format_server_version,
    epoch_bucket_expression,
)

#: Greenplum 6 reports PostgreSQL 9.4 (``server_version`` 90426 on 6.27).
GREENPLUM_MIN_SERVER_VERSION = 90400


class GreenplumAdapter(PostgresAdapter):
    """``PostgresAdapter`` for a Greenplum-family coordinator."""

    engine_label = "Greenplum"
    min_server_version = GREENPLUM_MIN_SERVER_VERSION
    min_server_version_reason = "Greenplum 6, the oldest release tripl supports, is built on"
    min_server_upgrade_target = "Greenplum 6"
    #: Greenplum's own catalogs, which ``information_schema.columns`` lists beside
    #: the user's tables.
    system_schemas = (*_SYSTEM_SCHEMAS, "gp_toolkit", "pg_aoseg", "pg_bitmapindex")

    @override
    def server_name(self, server_version: int) -> str:
        return f"This Greenplum server (PostgreSQL {_format_server_version(server_version)})"

    @override
    def _bucket_expression(self, time_column: str, interval_code: str) -> str:
        return epoch_bucket_expression(
            self._quote_ident(self._validate_column(time_column)), interval_code
        )
