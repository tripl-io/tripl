import asyncio
import contextlib
import contextvars
import os
import shutil
import smtplib
import socket
import uuid
import zlib
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Connection, Engine, Row, create_engine, event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from tripl.config import REGISTRATION_OPEN, settings

# Disable rate limiting in tests so the shared in-memory buckets across the
# session don't cause spurious 429s on repeated /auth/register calls.
settings.rate_limit_enabled = False

# Pin self-service registration open for the suite. This matches the shipped
# default (see Settings.registration_mode) but is set explicitly so the suite
# does not silently change behaviour if that default ever moves — most suites
# register a second/third user to exercise editor and viewer roles. Tests that
# assert the closed behaviour set the mode themselves via monkeypatch or a
# persisted override.
settings.registration_mode = REGISTRATION_OPEN

# Demos read the demo warehouse (core/demo_warehouse). The suite has no
# PostgreSQL, so pin the in-memory engine over the same model: "auto" would try
# the derived DSN first and only then fall back, which is slower and depends on
# what happens to listen on localhost. Two days of history is enough for a test
# that only needs "a demo project"; a test about the full story (three weekly
# promo sends, the release train, the whole-history scoring pass) monkeypatches
# ``demo_history_days`` back to the default for itself and builds its own demo.
settings.demo_warehouse_mode = "memory"
settings.demo_history_days = 2

# Cheap scrypt for the suite. Production's N=2**16 costs ~64MB and a noticeable
# fraction of a second per hash, and almost every test pays it several times:
# the ``client`` fixture registers a user, most suites register more and log
# in. The algorithm, the stored format and the rehash-on-login path are all
# unchanged — only the cost parameter drops. It must be set before
# ``tripl.main`` is imported, because ``auth_service`` hashes its timing-dummy
# password at import time. Nothing in the suite asserts the production cost.
import tripl.auth_utils as _auth_utils  # noqa: E402

_auth_utils.SCRYPT_N = 2**10
_auth_utils.SCRYPT_MAXMEM = _auth_utils._scrypt_maxmem(
    _auth_utils.SCRYPT_N, _auth_utils.SCRYPT_R, _auth_utils.SCRYPT_P
)

import tripl.services.settings.app_settings_service as _app_settings  # noqa: E402
from tripl.database import get_session  # noqa: E402

# ``tripl.main`` applies persisted service overrides at import, reading
# app_settings through the SYNC engine, which points at a PostgreSQL the suite
# does not have. It degrades correctly, but logs a full connection traceback;
# under xdist that output escapes capture and reads like a failure at the end of
# every run. The import sees a no-op, and the real function is put back for the
# tests that exercise it (test_app_settings).
_real_apply_startup_service_overrides = _app_settings.apply_startup_service_overrides
_app_settings.apply_startup_service_overrides = lambda session=None: []
from tripl.main import app  # noqa: E402

_app_settings.apply_startup_service_overrides = _real_apply_startup_service_overrides
from tripl.api.v1.auth import reset_status_cache  # noqa: E402
from tripl.context import OrgRef, bind_org, bound_request_id, reset_org  # noqa: E402
from tripl.core.adapters.registry import set_adapter_factory  # noqa: E402
from tripl.middleware.rate_limit import reset_rate_limiters  # noqa: E402
from tripl.models import Base  # noqa: E402
from tripl.models.data_source import TestStatus  # noqa: E402
from tripl.models.organization import DEFAULT_ORG_ID, DEFAULT_ORG_SLUG  # noqa: E402
from tripl.models.worker_queue import WorkerJob  # noqa: E402

# A model enum whose name starts with "Test"; test modules that import it made
# pytest try to collect it and warn once per worker.
TestStatus.__test__ = False  # type: ignore[attr-defined]
from tripl.jobs.db import set_worker_session_factory  # noqa: E402
from tripl.tests._default_org import (  # noqa: E402
    install_default_organization_seeding,
    install_test_row_default_org,
    seed_default_organization,
)
from tripl.tests._sqlite import enable_sqlite_foreign_keys  # noqa: E402

# Every schema built from the models — this one and each module's own engine —
# starts with the default organization every project belongs to (F20 PR1), and a
# row a test builds without an organization lands in it (F20 PR5: the models no
# longer default it, so application code that forgets still fails).
install_default_organization_seeding()
install_test_row_default_org()

TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"

engine = create_async_engine(TEST_DATABASE_URL)
TestSessionLocal = async_sessionmaker(engine, expire_on_commit=False)

# Enforce ON DELETE CASCADE in tests, matching production Postgres. Without it
# the in-memory DB leaves orphaned child rows on a parent delete (e.g. deleting
# a FieldDefinition strands its event_field_values), which then crashes the
# search reindexer on a NULL parent deref. StaticPool keeps one
# connection, so this fires once. See ``_sqlite`` for why it is shared.
enable_sqlite_foreign_keys(engine.sync_engine)


#: Whether anything has used ``engine`` since the last reset.
_shared_db_used = False


@event.listens_for(engine.sync_engine, "checkout")
def _mark_shared_db_used(*_args: object) -> None:
    global _shared_db_used
    _shared_db_used = True


#: Whether a job was written to ``engine`` since the last reset.
_jobs_written = False


@event.listens_for(engine.sync_engine, "before_cursor_execute")
def _mark_jobs_written(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
    global _jobs_written
    _jobs_written = _jobs_written or statement.startswith("INSERT INTO worker_jobs")


@pytest.fixture(scope="session", autouse=True)
async def _dispose_engine() -> AsyncGenerator[None]:
    """Close the shared async engine at session end.

    pytest-asyncio 1.x ignores a custom ``event_loop`` fixture; loop scope is
    pinned to ``session`` in pyproject so every test and fixture shares one loop
    and the StaticPool's single in-memory sqlite connection stays put. Disposing
    it here closes that connection deterministically (no ``ResourceWarning``).
    """
    yield
    await engine.dispose()


#: ``sqlite_master`` as ``create_all`` left it: every table and index with its
#: DDL. ``None`` until the first test in this process builds the schema.
_pristine_schema: tuple[Row[Any], ...] | None = None


def _schema_fingerprint(conn: Connection) -> tuple[Row[Any], ...]:
    return tuple(
        conn.exec_driver_sql(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).all()
    )


def _build_schema(conn: Connection) -> tuple[Row[Any], ...]:
    Base.metadata.drop_all(conn)
    Base.metadata.create_all(conn)
    return _schema_fingerprint(conn)


def _empty_all_tables(conn: Connection) -> None:
    # Children before parents, with foreign_keys=ON left as it is: no row that
    # references another survives to its parent's DELETE, so no ON DELETE action
    # fires and no constraint can trip.
    for table in reversed(Base.metadata.sorted_tables):
        conn.execute(table.delete())
    # Part of "what a fresh schema gave it": create_all seeds this row.
    seed_default_organization(conn)


@pytest.fixture(autouse=True)
async def setup_db() -> AsyncGenerator[None]:
    """Give every test an empty database with the full schema.

    The schema is built once per process (per xdist worker, each of which has
    its own in-memory database) and a test that opened the database is isolated
    by deleting every row afterwards — what a fresh schema gave it: the same
    tables and indexes, no rows, and rowids that restart at 1 (no model uses
    AUTOINCREMENT). A test that never opened it costs no reset.

    A test that changes the schema of the shared database itself (drops an
    index, creates a table) would leak that through a DELETE-only reset, so
    ``sqlite_master`` is compared after every such test and any drift gets a
    full ``drop_all`` + ``create_all``. Sync tests use the separate database of
    ``sync_session_factory``.
    """
    global _jobs_written, _pristine_schema, _shared_db_used
    _jobs_written = False
    if _pristine_schema is None:
        async with engine.begin() as conn:
            _pristine_schema = await conn.run_sync(_build_schema)
        _shared_db_used = False
    yield
    if not _shared_db_used:
        return
    async with engine.begin() as conn:
        if await conn.run_sync(_schema_fingerprint) == _pristine_schema:
            await conn.run_sync(_empty_all_tables)
        else:
            _pristine_schema = await conn.run_sync(_build_schema)
    _shared_db_used = False


@pytest.fixture(scope="session")
def _sync_db_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A database file with the full schema, built once per xdist worker."""
    path = tmp_path_factory.mktemp("sync_db_template") / "template.db"
    template = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(template)
    template.dispose()
    return path


@pytest.fixture
def sync_db_path(_sync_db_template: Path, tmp_path: Path) -> Path:
    """This test's own copy of the template: a file, so an async engine can open it too."""
    return Path(shutil.copyfile(_sync_db_template, tmp_path / "sync.db"))


@pytest.fixture
def sync_engine(sync_db_path: Path) -> Iterator[Engine]:
    """The worker's sync engine, enforcing foreign keys as PostgreSQL does."""
    sync = create_engine(f"sqlite:///{sync_db_path}")
    enable_sqlite_foreign_keys(sync)
    yield sync
    sync.dispose()


@pytest.fixture(autouse=True)
def _restore_worker_seams() -> Iterator[None]:
    """Undo a test's ``set_worker_session_factory`` and ``set_adapter_factory``."""
    yield
    set_worker_session_factory(None)
    set_adapter_factory(None)


@pytest.fixture
def sync_session_factory(sync_engine: Engine) -> sessionmaker[Session]:
    """Sessions on this test's database, which every worker task opens too."""
    factory = sessionmaker(sync_engine, expire_on_commit=False)
    set_worker_session_factory(factory)
    return factory


@pytest.fixture
def sync_session(sync_session_factory: sessionmaker[Session]) -> Iterator[Session]:
    with sync_session_factory() as session:
        yield session


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "no_default_org: do not bind the default organization around the test "
        "(for the org-context tests that assert what happens with none bound)",
    )


_CALENDAR_TEST_FILE = "test_demo_warehouse_model.py"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Keep only the requested CI shard when ``TRIPL_PYTEST_SHARD`` is set."""
    shard = os.environ.get("TRIPL_PYTEST_SHARD", "").strip()
    if not shard:
        return
    if shard == "calendar":
        items[:] = [item for item in items if item.path.name == _CALENDAR_TEST_FILE]
        return
    if shard == "demo":
        items[:] = [
            item
            for item in items
            if item.path.name.startswith("test_demo_") and item.path.name != _CALENDAR_TEST_FILE
        ]
        return
    if shard.startswith("core:"):
        idx_str, sep, total_str = shard.removeprefix("core:").partition("/")
        if not sep:
            msg = f"Invalid TRIPL_PYTEST_SHARD: {shard!r}"
            raise ValueError(msg)
        idx, total = int(idx_str), int(total_str)
        if not (0 <= idx < total):
            msg = f"Invalid TRIPL_PYTEST_SHARD bounds: {shard!r}"
            raise ValueError(msg)
        items[:] = [
            item
            for item in items
            if not item.path.name.startswith("test_demo_")
            and zlib.crc32(item.path.name.encode()) % total == idx
        ]
        return
    msg = f"Unknown TRIPL_PYTEST_SHARD: {shard!r}"
    raise ValueError(msg)


@pytest.fixture(autouse=True)
async def _bind_default_org(request: pytest.FixtureRequest) -> AsyncGenerator[None]:
    """Act in the default organization when a test calls a service directly.

    Outside HTTP nothing resolves an organization, and a slug lookup without one
    raises ``OrgContextMissing`` by design (F20 PR2). Every project a test makes
    lives in the default organization, so tests that call ``*_service.x(session,
    slug)`` act there. An HTTP request does not inherit this binding:
    ``OrgPathRewriteMiddleware`` unbinds for the request and the auth dependency
    resolves the organization as in production.

    Async on purpose: pytest-asyncio propagates contextvars set in an async
    fixture into the test, which a sync fixture's binding may not reach.
    """
    if request.node.get_closest_marker("no_default_org") is not None:
        yield
        return
    token = bind_org(OrgRef(id=DEFAULT_ORG_ID, slug=DEFAULT_ORG_SLUG))
    yield
    try:
        reset_org(token)
    except ValueError:
        # Teardown ran in a different Context than setup; unbind directly.
        bind_org(None)


@pytest.fixture(autouse=True)
def _reset_rate_limiters() -> None:
    """Drop accumulated bucket state between tests so order is irrelevant.

    Every limiter, an extension's too: a suite that reuses these fixtures
    (``pytest_plugins``) gets its own limiters reset without naming them.
    The cached ``/auth/status`` facts go too, so no test sees another's.
    """
    reset_rate_limiters()
    reset_status_cache()


async def _worker_jobs(session: AsyncSession) -> dict[uuid.UUID, str]:
    """``{id: task name}`` of every queued row the session's transaction sees."""
    # On the connection, so that reading does not flush the caller's pending rows.
    connection = await session.connection()
    rows = await connection.execute(select(WorkerJob.id, WorkerJob.task_name))
    return {row.id: row.task_name for row in rows}


async def override_get_session() -> AsyncGenerator[AsyncSession]:
    """The request's session, on the test database.

    A job a handler enqueued in its transaction and never committed is lost
    without an error, so the rows it left behind are compared after the close.
    """
    async with TestSessionLocal() as session:
        yield session
        written = await _worker_jobs(session) if _jobs_written and session.in_transaction() else {}
    if written:
        async with TestSessionLocal() as session:
            kept = await _worker_jobs(session)
        lost = sorted(written[job_id] for job_id in written.keys() - kept.keys())
        assert not lost, f"Session closed with uncommitted worker_jobs: {lost}"


app.dependency_overrides[get_session] = override_get_session


@pytest.fixture(autouse=True)
def _wire_worker_queue_sessions() -> Iterator[None]:
    """Route ``enqueue_now`` to the test SQLite DB and ``enqueue_sync`` to an
    isolated in-memory sync SQLite queue so unit tests never dial localhost:5432."""
    from sqlalchemy import create_engine as _create_sync_engine
    from sqlalchemy.orm import sessionmaker as _sync_sessionmaker
    from sqlalchemy.pool import StaticPool as _StaticPool

    from tripl.jobs.queue import (
        set_async_enqueue_session_factory,
        set_sync_enqueue_session_factory,
    )

    sync_q_engine = _create_sync_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=_StaticPool,
    )
    WorkerJob.__table__.create(sync_q_engine)  # type: ignore[attr-defined]
    sync_q_factory = _sync_sessionmaker(sync_q_engine, expire_on_commit=False)

    set_async_enqueue_session_factory(TestSessionLocal)
    set_sync_enqueue_session_factory(sync_q_factory)
    try:
        yield
    finally:
        set_async_enqueue_session_factory(None)
        set_sync_enqueue_session_factory(None)
        sync_q_engine.dispose()


# Names the suite uses as "a public destination": RFC 2606 example domains and
# Atlassian Cloud hosts. The SSRF guard (``reject_private_host``) resolves them
# and fails CLOSED, so on a runner without outbound DNS the webhook/Jira tests
# turned 200/201 into 422 "could not be resolved".
_HERMETIC_DNS_SUFFIXES = ("example.com", "example.net", "example.org", "atlassian.net")
# A public address (example.com's long-standing one), so the guard passes.
HERMETIC_DNS_ADDRESS = "93.184.216.34"
_real_getaddrinfo = socket.getaddrinfo


def _hermetic_getaddrinfo(host: object, *args: object, **kwargs: object) -> object:
    name = host.decode() if isinstance(host, bytes) else host
    if isinstance(name, str):
        name = name.rstrip(".").lower()
        if any(name == s or name.endswith("." + s) for s in _HERMETIC_DNS_SUFFIXES):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (HERMETIC_DNS_ADDRESS, 0))]
    return _real_getaddrinfo(host, *args, **kwargs)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _seed_demos_inline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run a demo's worker seed inline, so ``POST /projects/demo`` returns it ready.

    Production hands phase 2 to Celery (``worker/tasks/demo_provision.py``), and
    the seed hands the history fill after it to Celery again. Here both run on
    their own session and in a FRESH context — no organization or branch bound,
    only the request id the task carries — which is what the worker sees, so a
    seed step that leans on request state fails here too. With the suite's two
    days of history the first build covers it all and no fill is queued; a test
    that sets the full history gets the filled demo back.
    """
    from tripl.services.demo import demo_service
    from tripl.worker.demo import history as demo_history
    from tripl.worker.demo import provision as demo_provision

    def _inline(
        run: Callable[[AsyncSession, uuid.UUID], Awaitable[object]],
    ) -> Callable[[AsyncSession, uuid.UUID, str | None], Awaitable[None]]:
        async def _enqueue(
            caller: AsyncSession, project_id: uuid.UUID, request_id: str | None
        ) -> None:
            # The caller's engine, not the test one: some tests seed into a
            # database of their own.
            factory = async_sessionmaker(caller.bind, expire_on_commit=False)

            async def _task() -> None:
                with bound_request_id(request_id) if request_id else contextlib.nullcontext():
                    async with factory() as session:
                        await run(session, project_id)

            await asyncio.create_task(_task(), context=contextvars.Context())

        return _enqueue

    monkeypatch.setattr(
        demo_service, "enqueue_demo_seed", _inline(demo_provision.finish_demo_provision)
    )
    monkeypatch.setattr(
        demo_history,
        "enqueue_demo_history_fill",
        _inline(demo_history.finish_demo_history),
    )


@pytest.fixture
def demo_enqueued_deliveries() -> list[str]:
    """The alert delivery ids demo seeds queued in this test.

    Filled by :func:`_hold_demo_alert_deliveries`; a test that wants the
    deliveries actually sent runs ``send_alert_delivery`` on them itself.
    """
    return []


@pytest.fixture(autouse=True)
def _hold_demo_alert_deliveries(
    monkeypatch: pytest.MonkeyPatch, demo_enqueued_deliveries: list[str]
) -> None:
    """Record the deliveries a demo seed queues, so that a test can inspect them.

    The delivery rows themselves are written exactly as in production, ``pending``.
    """
    from tripl.worker.demo import pipeline as demo_pipeline

    async def _record(_session: AsyncSession, delivery_ids: list[str]) -> None:
        demo_enqueued_deliveries.extend(delivery_ids)

    monkeypatch.setattr(demo_pipeline, "enqueue_alert_deliveries", _record)


@pytest.fixture(autouse=True)
def _hermetic_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve the suite's placeholder public hosts without the live resolver.

    Every other name still goes to the real resolver, so nothing that expects a
    lookup to FAIL changes, and a test that patches ``getaddrinfo`` itself
    (e.g. to a metadata IP) still wins, being applied after this fixture.
    """
    monkeypatch.setattr(socket, "getaddrinfo", _hermetic_getaddrinfo)


class NetworkAccessError(RuntimeError):
    """Raised by the ``deny_network`` tripwire on any outbound attempt."""


@pytest.fixture
def deny_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Trip on ANY outbound network attempt (socket/httpx/smtplib).

    The in-memory SQLite DB and the in-process ASGI transport never open a real
    socket, so this only fires on genuine egress — making it the capstone guard
    for asserting the demo stack (provisioning, alert dispatch, metric
    collection over the demo warehouse's in-memory engine) is fully local. Opt-in and not
    autouse, so it never affects tests that don't request it.
    """

    def _blocked(*_args: object, **_kwargs: object) -> object:
        raise NetworkAccessError("outbound network attempted from a demo path")

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(smtplib, "SMTP", _blocked)
    monkeypatch.setattr(smtplib, "SMTP_SSL", _blocked)
    monkeypatch.setattr(httpx.Client, "send", _blocked)
    monkeypatch.setattr(httpx.AsyncClient, "send", _blocked)
    yield


@pytest.fixture
async def anon_client() -> AsyncGenerator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
async def client(anon_client: AsyncClient) -> AsyncGenerator[AsyncClient]:
    resp = await anon_client.post(
        "/api/v1/auth/register",
        json={
            "email": "test@example.com",
            "password": "Password123!",
            "name": "Test User",
        },
    )
    assert resp.status_code == 201
    yield anon_client
