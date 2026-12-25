"""Alembic's logging setup leaves the loggers of the process that ran it working."""

from __future__ import annotations

import importlib.metadata
import logging
import runpy
from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from alembic import command, context
from alembic.config import Config

from tripl.core.demo_warehouse import provision

BACKEND_DIR = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    root, main = logging.getLogger(), logging.getLogger("__main__")
    handlers, root_level, main_level = list(root.handlers), root.level, main.level
    yield
    root.handlers[:] = handlers
    root.setLevel(root_level)
    main.setLevel(main_level)


def _run_env_py(config: Config, _revision: str = "head") -> None:
    """Run the real env.py with the given config and no database."""
    with (
        patch.object(context, "config", config, create=True),
        patch.object(context, "is_offline_mode", return_value=True, create=True),
        patch.object(context, "configure", create=True),
        patch.object(context, "begin_transaction", return_value=nullcontext(), create=True),
        patch.object(context, "run_migrations", create=True),
    ):
        runpy.run_path(str(BACKEND_DIR / "alembic" / "env.py"))


@pytest.mark.parametrize("name", ["tripl.migrate", "tripl.core.demo_warehouse.provision", "ext"])
def test_running_env_py_keeps_existing_loggers_enabled(name: str) -> None:
    logger = logging.getLogger(name)
    _run_env_py(Config(BACKEND_DIR / "alembic.ini"))
    assert not logger.disabled
    assert logger.isEnabledFor(logging.ERROR)


def test_migrate_run_as_main_prints_its_own_log_lines(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail_provision() -> None:
        raise RuntimeError("no warehouse")

    upgraded: list[str] = []
    points = [
        SimpleNamespace(name=name, value=name, load=lambda name=name: lambda: upgraded.append(name))
        for name in ("enterprise", "other")
    ]
    # tripl.migrate opens alembic.ini relative to the working directory.
    monkeypatch.chdir(BACKEND_DIR)
    monkeypatch.setattr(command, "upgrade", _run_env_py)
    monkeypatch.setattr(provision, "provision", fail_provision)
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda **_: points)

    runpy.run_path(str(BACKEND_DIR / "src" / "tripl" / "migrate.py"), run_name="__main__")

    assert upgraded == ["enterprise", "other"]
    printed = capsys.readouterr().err
    assert "migrate.demo_warehouse" in printed
    assert "migrate.extension name=enterprise" in printed
    assert "migrate.extension name=other" in printed
