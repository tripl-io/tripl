"""The migration that folds an operator ``key='ai'`` row into ``key='service'``."""

from __future__ import annotations

import importlib.util
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

from tripl.models.app_setting import AppSetting
from tripl.models.organization import Organization

_MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "alembic"
    / "versions"
    / "e9b2d4f6a8c1_fold_legacy_ai_settings_row.py"
)

_app_settings = AppSetting.__table__
_organizations = Organization.__table__


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("_fold_legacy_ai_settings", _MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def conn(sync_engine: sa.Engine) -> Iterator[sa.Connection]:
    with sync_engine.begin() as connection:
        yield connection


def _upgrade(conn: sa.Connection) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        _migration().upgrade()


def _downgrade(conn: sa.Connection) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        _migration().downgrade()


def _operator_rows(conn: sa.Connection) -> dict[str, object]:
    rows = conn.execute(
        sa.select(_app_settings.c.key, _app_settings.c.value).where(
            _app_settings.c.organization_id.is_(None)
        )
    ).all()
    return {row.key: row.value for row in rows}


def test_merges_ai_row_into_service_with_service_keys_winning(conn: sa.Connection) -> None:
    conn.execute(
        _app_settings.insert(),
        [
            {
                "id": uuid.uuid4(),
                "key": "ai",
                "value": {
                    "ai_model": "old-model",
                    "ai_api_key": "enc-from-ai",
                    "ai_enabled": True,
                },
                "organization_id": None,
            },
            {
                "id": uuid.uuid4(),
                "key": "service",
                "value": {
                    "ai_model": "new-model",
                    "smtp_host": "mail.example.com",
                },
                "organization_id": None,
            },
        ],
    )

    _upgrade(conn)

    assert _operator_rows(conn) == {
        "service": {
            "ai_model": "new-model",
            "ai_api_key": "enc-from-ai",
            "ai_enabled": True,
            "smtp_host": "mail.example.com",
        }
    }


def test_promotes_ai_row_when_no_service_row_exists(conn: sa.Connection) -> None:
    conn.execute(
        _app_settings.insert(),
        {
            "id": uuid.uuid4(),
            "key": "ai",
            "value": {"ai_enabled": True, "ai_model": "gpt-4o-mini"},
            "organization_id": None,
        },
    )

    _upgrade(conn)

    assert _operator_rows(conn) == {
        "service": {"ai_enabled": True, "ai_model": "gpt-4o-mini"},
    }


def test_deletes_empty_ai_row_without_creating_service_row(conn: sa.Connection) -> None:
    conn.execute(
        _app_settings.insert(),
        {
            "id": uuid.uuid4(),
            "key": "ai",
            "value": {},
            "organization_id": None,
        },
    )

    _upgrade(conn)

    assert _operator_rows(conn) == {}


def test_leaves_organization_rows_and_other_operator_keys_untouched(conn: sa.Connection) -> None:
    org_id = uuid.uuid4()
    conn.execute(
        _organizations.insert(),
        {"id": org_id, "slug": "acme", "name": "Acme"},
    )
    conn.execute(
        _app_settings.insert(),
        [
            {
                "id": uuid.uuid4(),
                "key": "ai",
                "value": {"ai_enabled": True},
                "organization_id": None,
            },
            {
                "id": uuid.uuid4(),
                "key": "ai",
                "value": {"ai_model": "org-row"},
                "organization_id": org_id,
            },
            {
                "id": uuid.uuid4(),
                "key": "service",
                "value": {"ai_model": "org-service"},
                "organization_id": org_id,
            },
            {
                "id": uuid.uuid4(),
                "key": "telemetry",
                "value": {"instance_id": "abc"},
                "organization_id": None,
            },
        ],
    )

    _upgrade(conn)

    assert _operator_rows(conn) == {
        "service": {"ai_enabled": True},
        "telemetry": {"instance_id": "abc"},
    }
    org_rows = {
        row.key: row.value
        for row in conn.execute(
            sa.select(_app_settings.c.key, _app_settings.c.value).where(
                _app_settings.c.organization_id == org_id
            )
        ).all()
    }
    assert org_rows == {
        "ai": {"ai_model": "org-row"},
        "service": {"ai_model": "org-service"},
    }


def test_upgrade_downgrade_upgrade_is_idempotent(conn: sa.Connection) -> None:
    conn.execute(
        _app_settings.insert(),
        [
            {
                "id": uuid.uuid4(),
                "key": "ai",
                "value": {"ai_api_key": "enc-key", "ai_model": "old-model"},
                "organization_id": None,
            },
            {
                "id": uuid.uuid4(),
                "key": "service",
                "value": {"ai_model": "new-model"},
                "organization_id": None,
            },
        ],
    )

    _upgrade(conn)
    _downgrade(conn)
    _upgrade(conn)

    assert _operator_rows(conn) == {
        "service": {"ai_api_key": "enc-key", "ai_model": "new-model"},
    }
