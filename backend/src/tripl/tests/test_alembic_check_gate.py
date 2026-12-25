"""CI compares the migrated Postgres schema with the ORM through ``alembic check``."""

import re
import runpy
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from alembic import context
from alembic.config import Config

from tripl.models import Base

BACKEND = Path(__file__).resolve().parents[3]
WORKFLOW = BACKEND.parent / ".github" / "workflows" / "ci.yml"


def _env() -> dict:
    settings = SimpleNamespace(database_url="postgresql+asyncpg://tripl:tripl@db/tripl")
    with (
        patch("tripl.config.settings", settings),
        patch.object(context, "config", Config(), create=True),
        patch.object(context, "is_offline_mode", return_value=True, create=True),
        patch.object(context, "configure", create=True),
        patch.object(context, "begin_transaction", return_value=nullcontext(), create=True),
        patch.object(context, "run_migrations", create=True),
    ):
        return runpy.run_path(str(BACKEND / "alembic" / "env.py"))


def test_only_reflected_migration_only_indexes_are_ignored() -> None:
    env = _env()
    include = env["include_object"]
    names = env["_MIGRATION_ONLY_INDEXES"]
    assert names
    for name in names:
        assert not include(None, name, "index", True, None), name
        assert include(None, name, "index", False, None), name
        assert include(None, name, "table", True, None), name
    for table in Base.metadata.tables.values():
        for index in table.indexes:
            assert include(index, index.name, "index", True, None), index.name


def test_ignored_indexes_exist_in_migrations_and_not_in_the_orm() -> None:
    names = _env()["_MIGRATION_ONLY_INDEXES"]
    sql = (BACKEND / "alembic" / "baseline_schema.sql").read_text()
    created = set(re.findall(r"^CREATE (?:UNIQUE )?INDEX (\w+) ", sql, re.M))
    declared = {index.name for table in Base.metadata.tables.values() for index in table.indexes}
    assert names <= created
    assert not names & declared


def test_ci_runs_the_check_on_head_and_for_model_changes() -> None:
    workflow = WORKFLOW.read_text()
    upgrade = workflow.index("uv run alembic upgrade head")
    check = workflow.index("run: uv run alembic check")
    downgrade = workflow.index("uv run alembic downgrade base")
    assert upgrade < check < downgrade
    scope = re.search(
        r'git diff --name-only "\$merge_base" HEAD -- ([^)]*alembic[^)]*)\)', workflow
    )
    assert scope is not None
    assert {"backend/alembic", "backend/src/tripl/models"} <= set(scope[1].split())
