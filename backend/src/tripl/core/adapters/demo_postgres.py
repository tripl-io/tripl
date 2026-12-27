"""PostgreSQL adapter for the shared demo warehouse, running as the reader role.

Connection parameters come from settings, so the host skips the private-address
check (``registry.vetted_address``). Never pass a ``DataSource`` host here.

Before every ``execute`` the cursor refuses SQL that fails
``check_demo_warehouse_sql``. It then sends the session pins and
:data:`READER_RESOURCE_PINS` again, so a setting changed by one query cannot
reach the next. Other ways to send a statement (``executemany``, ``stream``,
``copy``, server cursors) raise, because they would skip both steps.
"""

from __future__ import annotations

from psycopg import sql

from tripl.core.adapters.measure_validator import check_demo_warehouse_sql
from tripl.core.adapters.postgres import PostgresAdapter, rearming_cursor
from tripl.core.demo_warehouse import schema

#: The reader's statement timeout, also set on the role (provision.py).
READER_STATEMENT_TIMEOUT_SECONDS = 15
#: Sent before every statement: a session may change the role's own defaults
#: (provision.py). ``temp_file_limit`` bounds only spilling to disk. Without the
#: memory and parallelism limits one demo query could exhaust the server's memory,
#: and by default that server also holds tripl's own database.
#: ``temp_file_limit`` is not listed because only a superuser may change it.
READER_RESOURCE_PINS: tuple[tuple[str, str], ...] = (
    ("work_mem", "16MB"),
    ("hash_mem_multiplier", "1"),
    ("max_parallel_workers_per_gather", "0"),
    ("max_parallel_workers", "0"),
    ("idle_in_transaction_session_timeout", "30s"),
)


class DemoPostgresAdapter(PostgresAdapter):
    """``PostgresAdapter`` on the demo warehouse, as the reader role."""

    #: Which engine serves a ``demo`` source (shown on its connection status).
    engine = "postgres"

    def __init__(
        self,
        host: str,
        port: int,
        database: str,
        username: str,
        password: str,
        timeout_seconds: int | None = None,
        sslmode: str | None = None,
    ) -> None:
        statement_timeout = min(
            timeout_seconds or READER_STATEMENT_TIMEOUT_SECONDS, READER_STATEMENT_TIMEOUT_SECONDS
        )
        super().__init__(
            host=host,
            port=port,
            database=database,
            username=username,
            password=password,
            timeout_seconds=statement_timeout,
            # The in-stack server speaks plaintext on the private network; a
            # DEMO_WAREHOUSE_URL that names a mode keeps it.
            sslmode=sslmode or "disable",
            search_path=schema.WAREHOUSE_SCHEMA,
        )
        pins = "; ".join(
            sql.SQL("SET {} TO {}")
            .format(sql.Identifier(name), sql.Literal(value))
            .as_string(self._conn)
            for name, value in (
                *self._session_settings(statement_timeout, schema.WAREHOUSE_SCHEMA),
                *READER_RESOURCE_PINS,
            )
        )
        # PostgresAdapter already refuses server-side cursors and re-arms its own
        # pins; the reader's cursor re-arms the longer list and checks first.
        self._conn.cursor_factory = rearming_cursor(pins, check=check_demo_warehouse_sql)
