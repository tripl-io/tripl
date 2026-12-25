"""Shared conversion for PostgreSQL migration tests using asyncpg."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import Engine, create_engine, text

_PG_URL = os.environ.get("TRIPL_TEST_PG_URL")
_PG_REQUIRED = os.environ.get("TRIPL_TEST_PG_REQUIRED") == "1"


def _engine_or_skip() -> Engine:
    if not _PG_URL:
        if _PG_REQUIRED:
            pytest.fail(
                "TRIPL_TEST_PG_REQUIRED=1 but TRIPL_TEST_PG_URL is unset — the "
                "PostgreSQL concurrency gate cannot be allowed to skip in CI"
            )
        pytest.skip("TRIPL_TEST_PG_URL is not set; PostgreSQL concurrency gate skipped")
    engine = create_engine(_PG_URL, poolclass=None)
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        engine.dispose()
        if _PG_REQUIRED:
            pytest.fail(f"TRIPL_TEST_PG_REQUIRED=1 but PostgreSQL is unreachable: {exc}")
        pytest.skip(f"PostgreSQL unreachable ({exc}); concurrency gate skipped")
    return engine


def asyncpg_url() -> str:
    assert _PG_URL is not None
    prefix = "postgresql+psycopg://"
    if not _PG_URL.startswith(prefix):
        pytest.skip("TRIPL_TEST_PG_URL must use postgresql+psycopg for asyncpg tests")
    return "postgresql+asyncpg://" + _PG_URL.removeprefix(prefix)
