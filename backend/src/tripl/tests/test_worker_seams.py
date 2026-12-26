"""The worker's two test seams: where its sessions and its warehouse adapters come from.

Both are read at call time. A task module that captured the factory at import would
keep opening the real database under a test, so every module is checked.
"""

from __future__ import annotations

import importlib
import pkgutil
from types import ModuleType

import pytest
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters import registry
from tripl.jobs import db
from tripl.models.data_source import DataSource
from tripl.tests._fake_warehouse import FakeWarehouse
from tripl.worker import db as worker_db
from tripl.worker import tasks

_MODULES = [
    importlib.import_module(info.name)
    for info in pkgutil.walk_packages(tasks.__path__, f"{tasks.__name__}.")
]


def _holding(name: str, home: ModuleType) -> list[ModuleType]:
    modules = [home, *(module for module in _MODULES if hasattr(module, name))]
    assert len(modules) > 1
    return modules


@pytest.mark.parametrize("module", _holding("_get_sync_session", db), ids=lambda m: m.__name__)
def test_every_task_module_opens_its_sessions_from_the_worker_factory(
    module: ModuleType, sync_session_factory: sessionmaker[Session]
) -> None:
    with module._get_sync_session() as session:
        assert session.get_bind() is sync_session_factory.kw["bind"]

    sentinel = object()
    db.set_worker_session_factory(lambda: sentinel)  # type: ignore[arg-type,return-value]
    assert module._get_sync_session() is sentinel


@pytest.mark.parametrize("module", _holding("_build_adapter", worker_db), ids=lambda m: m.__name__)
def test_every_task_module_builds_its_adapters_with_the_adapter_factory(
    module: ModuleType,
) -> None:
    source = DataSource(db_type="no such warehouse")
    warehouse = FakeWarehouse()
    built: list[DataSource] = []

    def build(ds: DataSource) -> FakeWarehouse:
        built.append(ds)
        return warehouse

    registry.set_adapter_factory(build)
    assert module._build_adapter(source) is warehouse
    assert built == [source]


def test_none_restores_the_engine_pool_and_the_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    pooled = object()
    monkeypatch.setattr(db, "SyncSessionLocal", lambda: pooled)
    db.set_worker_session_factory(lambda: object())  # type: ignore[arg-type,return-value]
    registry.set_adapter_factory(lambda _ds: FakeWarehouse())

    db.set_worker_session_factory(None)
    registry.set_adapter_factory(None)

    assert db._get_sync_session() is pooled
    with pytest.raises(ValueError, match="Unsupported db_type"):
        registry.build_adapter(DataSource(db_type="no such warehouse"))
