"""Shared full-history (23-day) SQLite demo snapshot for slow backend demo tests.

Three backend tests (`test_demo_contract`, `test_demo_v5_provisioning`, and
`test_demo_seeded_signals`) each provision a full-history demo from scratch (~3.5
minutes apiece on CI). This helper builds one real full-history demo per pytest
run (synchronized across xdist workers with an ``flock``) into a SQLite file, and
each test receives an isolated ``shutil.copy2`` copy of that database.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import shutil
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from tripl.config import settings
from tripl.database import get_session
from tripl.main import app
from tripl.models import Base
from tripl.services.demo import demo_status
from tripl.tests._sqlite import enable_sqlite_foreign_keys
from tripl.worker.demo import pipeline as demo_pipeline

_SNAPSHOT_USER_EMAIL = "full-demo-snapshot@example.com"
_SNAPSHOT_USER_PASSWORD = "Password123!"
_SNAPSHOT_USER_NAME = "Full Demo Snapshot"


@dataclass(frozen=True)
class FullDemoSnapshot:
    db_path: Path
    slug: str
    project_id: uuid.UUID
    response_status: int
    response_json: dict[str, Any]
    elapsed_seconds: float
    enqueued_deliveries: tuple[str, ...]


@dataclass(frozen=True)
class FullDemoEnv:
    client: AsyncClient
    session_factory: async_sessionmaker[AsyncSession]
    snapshot: FullDemoSnapshot


def _load_snapshot(db_path: Path, meta_path: Path) -> FullDemoSnapshot:
    raw = json.loads(meta_path.read_text(encoding="utf-8"))
    return FullDemoSnapshot(
        db_path=db_path,
        slug=str(raw["slug"]),
        project_id=uuid.UUID(str(raw["project_id"])),
        response_status=int(raw["response_status"]),
        response_json=dict(raw["response_json"]),
        elapsed_seconds=float(raw["elapsed_seconds"]),
        enqueued_deliveries=tuple(str(item) for item in raw["enqueued_deliveries"]),
    )


async def _build_snapshot(building_db: Path, meta_tmp: Path) -> None:
    building_db.unlink(missing_ok=True)
    building_engine = create_async_engine(f"sqlite+aiosqlite:///{building_db}")
    enable_sqlite_foreign_keys(building_engine.sync_engine)
    building_sessionmaker = async_sessionmaker(building_engine, expire_on_commit=False)

    previous_override = app.dependency_overrides.get(get_session)
    previous_warehouse_mode = settings.demo_warehouse_mode
    previous_history_days = settings.demo_history_days
    previous_enqueue_deliveries = demo_pipeline.enqueue_alert_deliveries
    captured: list[str] = []

    async def _override_get_session() -> AsyncGenerator[AsyncSession]:
        async with building_sessionmaker() as session:
            yield session

    async def _record_deliveries(_session: AsyncSession, delivery_ids: list[str]) -> None:
        captured.extend(delivery_ids)

    try:
        async with building_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        app.dependency_overrides[get_session] = _override_get_session
        settings.demo_warehouse_mode = "memory"
        settings.demo_history_days = demo_status.DEMO_HISTORY_DAYS
        demo_pipeline.enqueue_alert_deliveries = _record_deliveries

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            register_resp = await ac.post(
                "/api/v1/auth/register",
                json={
                    "email": _SNAPSHOT_USER_EMAIL,
                    "password": _SNAPSHOT_USER_PASSWORD,
                    "name": _SNAPSHOT_USER_NAME,
                },
            )
            assert register_resp.status_code == 201, register_resp.text

            started = time.perf_counter()
            demo_resp = await ac.post("/api/v1/projects/demo")
            elapsed = time.perf_counter() - started
            assert demo_resp.status_code == 202, demo_resp.text
            body = demo_resp.json()
            assert body["generation_status"] == "ready", body

        meta_tmp.write_text(
            json.dumps(
                {
                    "slug": body["slug"],
                    "project_id": body["id"],
                    "response_status": demo_resp.status_code,
                    "response_json": body,
                    "elapsed_seconds": elapsed,
                    "enqueued_deliveries": captured,
                }
            ),
            encoding="utf-8",
        )
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_session, None)
        else:
            app.dependency_overrides[get_session] = previous_override
        settings.demo_warehouse_mode = previous_warehouse_mode
        settings.demo_history_days = previous_history_days
        demo_pipeline.enqueue_alert_deliveries = previous_enqueue_deliveries
        await building_engine.dispose()


async def ensure_full_demo_snapshot(tmp_path_factory: pytest.TempPathFactory) -> FullDemoSnapshot:
    """Return the shared full-history demo snapshot, building it once across workers."""
    snapshot_dir = tmp_path_factory.getbasetemp().parent / "tripl-full-demo-snapshot"
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    db_path = snapshot_dir / "full_demo.db"
    meta_path = snapshot_dir / "meta.json"
    lock_path = snapshot_dir / ".lock"

    with lock_path.open("a+b") as lock_file:
        await asyncio.to_thread(fcntl.flock, lock_file.fileno(), fcntl.LOCK_EX)
        try:
            if db_path.exists() and meta_path.exists():
                return _load_snapshot(db_path, meta_path)

            building_db = snapshot_dir / "building.db"
            meta_tmp = snapshot_dir / "meta.json.tmp"
            await _build_snapshot(building_db, meta_tmp)
            building_db.replace(db_path)
            meta_tmp.replace(meta_path)
            return _load_snapshot(db_path, meta_path)
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


@contextlib.asynccontextmanager
async def open_full_demo_env(
    snapshot: FullDemoSnapshot, tmp_path: Path
) -> AsyncIterator[FullDemoEnv]:
    """Open an isolated async client and session factory over a copy of ``snapshot``."""
    db_copy = tmp_path / "full_demo_copy.db"
    shutil.copy2(snapshot.db_path, db_copy)

    local_engine = create_async_engine(f"sqlite+aiosqlite:///{db_copy}")
    enable_sqlite_foreign_keys(local_engine.sync_engine)
    local_sessionmaker = async_sessionmaker(local_engine, expire_on_commit=False)
    previous_override = app.dependency_overrides.get(get_session)
    previous_warehouse_mode = settings.demo_warehouse_mode
    previous_history_days = settings.demo_history_days

    async def _override_get_session() -> AsyncGenerator[AsyncSession]:
        async with local_sessionmaker() as session:
            yield session

    app.dependency_overrides[get_session] = _override_get_session
    settings.demo_warehouse_mode = "memory"
    settings.demo_history_days = demo_status.DEMO_HISTORY_DAYS
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            login_resp = await ac.post(
                "/api/v1/auth/login",
                json={"email": _SNAPSHOT_USER_EMAIL, "password": _SNAPSHOT_USER_PASSWORD},
            )
            assert login_resp.status_code == 200, login_resp.text
            yield FullDemoEnv(client=ac, session_factory=local_sessionmaker, snapshot=snapshot)
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_session, None)
        else:
            app.dependency_overrides[get_session] = previous_override
        settings.demo_warehouse_mode = previous_warehouse_mode
        settings.demo_history_days = previous_history_days
        await local_engine.dispose()


@contextlib.contextmanager
def open_full_demo_sync_factory(
    snapshot: FullDemoSnapshot, tmp_path: Path
) -> Iterator[sessionmaker[Session]]:
    """Open an isolated sync session factory over a copy of ``snapshot``."""
    db_copy = tmp_path / "demo_deliveries.db"
    shutil.copy2(snapshot.db_path, db_copy)

    sync_engine = create_engine(f"sqlite:///{db_copy}")
    enable_sqlite_foreign_keys(sync_engine)
    try:
        yield sessionmaker(sync_engine, expire_on_commit=False)
    finally:
        sync_engine.dispose()
