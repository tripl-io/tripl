"""Fork-safety tests for the worker's shared sync engine."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy import create_engine as _sa_create_engine

from tripl.config import settings
from tripl.worker import db

TEST_SYNC_DATABASE_URL = "sqlite:///:memory:"


def _sqlite_safe_create_engine(url: Any, **kwargs: Any) -> Engine:
    if str(url).startswith("sqlite"):
        kwargs.pop("pool_size", None)
        kwargs.pop("max_overflow", None)
    return _sa_create_engine(url, **kwargs)


@pytest.fixture(autouse=True)
def _reset_sync_engine(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(db, "create_engine", _sqlite_safe_create_engine)
    db.dispose_engine()
    yield
    db.dispose_engine()


def test_dispose_engine_resets_globals_and_rebuilds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "sync_database_url", TEST_SYNC_DATABASE_URL)
    db.SyncSessionLocal()
    assert db._engine is not None
    assert db._session_local is not None

    db.dispose_engine()

    assert db._engine is None
    assert db._session_local is None
    with db.SyncSessionLocal() as session:
        assert session.execute(text("SELECT 1")).scalar() == 1
    assert db._engine is not None


def test_dispose_engine_is_noop_when_uninitialized() -> None:
    assert db._engine is None
    db.dispose_engine()
    assert db._engine is None
    assert db._session_local is None
