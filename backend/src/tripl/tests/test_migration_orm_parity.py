"""How ``alembic/env.py`` reads the database URL."""

import runpy
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from alembic import context
from alembic.config import Config

ALEMBIC_DIR = Path(__file__).resolve().parents[3] / "alembic"


def test_alembic_env_accepts_percent_encoded_password() -> None:
    url = "postgresql+asyncpg://tripl:p%40ss@db/tripl"
    seen: list[str] = []
    with (
        patch("tripl.config.settings", SimpleNamespace(database_url=url)),
        patch.object(context, "config", Config(), create=True),
        patch.object(context, "is_offline_mode", return_value=True, create=True),
        patch.object(
            context,
            "configure",
            side_effect=lambda **kwargs: seen.append(kwargs["url"]),
            create=True,
        ),
        patch.object(context, "begin_transaction", return_value=nullcontext(), create=True),
        patch.object(context, "run_migrations", create=True),
    ):
        runpy.run_path(str(ALEMBIC_DIR / "env.py"))
    assert seen == [url]
