"""One project's broken digest or sunset message does not stop the other projects'."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

import tripl.worker.app  # noqa: F401  (registers the tasks first)
from tripl.models import Base
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.project import Project
from tripl.worker.tasks.alerts import check_deprecated_sunset_events, send_weekly_plan_digest

_DIGEST = "tripl.worker.tasks.alerts_digest"
_TASKS = [
    (send_weekly_plan_digest, "_build_plan_digest_message"),
    (check_deprecated_sunset_events, "_build_sunset_alert_message"),
]


@pytest.fixture
def factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'digest_isolation.db'}")
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


@pytest.mark.parametrize(("task", "builder"), _TASKS)
@pytest.mark.parametrize("broken", ["Alpha", "Beta", "Gamma"])
def test_a_failed_build_costs_only_its_own_project(
    factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    task: object,
    builder: str,
    broken: str,
) -> None:
    with factory() as session:
        for name in ("Alpha", "Beta", "Gamma"):
            project = Project(
                id=uuid.uuid4(), name=name, slug=name.lower(), description="", is_demo=False
            )
            session.add(project)
            session.add_all(
                AlertDestination(
                    id=uuid.uuid4(),
                    project_id=project.id,
                    type=AlertDestinationType.slack.value,
                    name=f"{name} {index}",
                    enabled=True,
                    webhook_url_encrypted="fake-secret",
                )
                for index in (1, 2)
            )
        session.commit()

    built: list[str] = []
    reached: list[str] = []

    def build(session: Session, *, project: Project, now: datetime) -> str:
        built.append(project.name)
        if project.name == broken:
            raise RuntimeError("bad row")
        return f"message for {project.name}"

    def send(*, destination: AlertDestination, message: str, **_: object) -> None:
        reached.append(destination.name)

    monkeypatch.setattr(f"{_DIGEST}._get_sync_session", factory)
    monkeypatch.setattr(f"{_DIGEST}.{builder}", build)
    monkeypatch.setattr(f"{_DIGEST}._send_digest_to_destination", send)

    result = task.run()  # type: ignore[attr-defined]

    healthy = [name for name in ("Alpha", "Beta", "Gamma") if name != broken]
    assert built == ["Alpha", "Beta", "Gamma"], "one build per project"
    assert reached == [f"{name} {index}" for name in healthy for index in (1, 2)]
    assert result == {"destinations_checked": 6, "sent": 4, "failed": 2}
