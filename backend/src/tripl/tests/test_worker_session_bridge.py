"""``run_in_worker_session``: a sync task gets the async service's value back."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from sqlalchemy.pool import NullPool

from tripl.services.orgs import org_deletion_service
from tripl.services.settings import telemetry_service
from tripl.worker import db as worker_db
from tripl.worker.demo import history as demo_history
from tripl.worker.demo import provision as demo_provision_runner
from tripl.worker.tasks import demo_provision, health, org_delete, telemetry

ID = str(uuid.uuid4())
PURGED = org_deletion_service.PurgeResult(slug="a", projects=2, blobs_deleted=3, blobs_failed=0)


class _Session:
    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None


class _Engine:
    def __init__(self, poolclass: object) -> None:
        self.poolclass = poolclass
        self.disposed = False

    async def dispose(self) -> None:
        self.disposed = True


@pytest.fixture
def engines(monkeypatch: pytest.MonkeyPatch) -> list[_Engine]:
    created: list[_Engine] = []

    def create(_url: str, *, poolclass: object, connect_args: object) -> _Engine:
        created.append(_Engine(poolclass))
        return created[-1]

    monkeypatch.setattr(worker_db, "create_async_engine", create)
    monkeypatch.setattr(worker_db, "async_sessionmaker", lambda *_a, **_k: _Session)
    return created


def test_each_call_owns_an_engine_and_disposes_it_even_when_the_service_fails(
    engines: list[_Engine],
) -> None:
    async def answer(_session: object) -> int:
        return 42

    async def fail(_session: object) -> int:
        raise RuntimeError("no database")

    assert worker_db.run_in_worker_session(answer) == 42
    with pytest.raises(RuntimeError, match="no database"):
        worker_db.run_in_worker_session(fail)

    assert [(e.poolclass, e.disposed) for e in engines] == [(NullPool, True), (NullPool, True)]


def _service(value: object) -> Callable[..., Awaitable[Any]]:
    async def call(session: object, *_args: object, **_kwargs: object) -> Any:
        assert isinstance(session, _Session)
        return value

    return call


@pytest.mark.parametrize(
    ("module", "service", "returned", "task", "expected"),
    [
        (
            demo_provision_runner,
            "finish_demo_provision",
            "ready",
            demo_provision.seed_demo_project,
            "ready",
        ),
        (
            demo_history,
            "finish_demo_history",
            "continued",
            demo_provision.fill_demo_history,
            "continued",
        ),
        (health, "snapshot_all_projects", {"written": 1}, health.snapshot_project_health, None),
        (telemetry_service, "send", {"sent": True}, telemetry.send_telemetry, None),
        (
            org_deletion_service,
            "requeue_stranded_deletions",
            [uuid.UUID(ID)],
            org_delete.requeue_stranded_org_deletions,
            {"requeued": [ID]},
        ),
        (
            org_deletion_service,
            "purge_organization",
            PURGED,
            org_delete.purge_organization,
            {"purged": True, "slug": "a", "projects": 2, "blobs_deleted": 3, "blobs_failed": 0},
        ),
        (
            org_deletion_service,
            "purge_organization",
            None,
            org_delete.purge_organization,
            {"purged": False},
        ),
    ],
)
def test_each_task_returns_what_its_service_answered(
    engines: list[_Engine],
    monkeypatch: pytest.MonkeyPatch,
    module: Any,
    service: str,
    returned: object,
    task: Any,
    expected: object,
) -> None:
    monkeypatch.setattr(telemetry_service, "inactive_reason", lambda: None)
    monkeypatch.setattr(module, service, _service(returned))
    takes_id = task.name.rsplit(".", 1)[-1] in {
        "seed_demo_project",
        "fill_demo_history",
        "purge_organization",
    }

    result = task.run(*([ID] if takes_id else []))

    assert result == (returned if expected is None else expected)
    assert [engine.disposed for engine in engines] == [True]
