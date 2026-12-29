"""One project's broken weekly digest does not stop the other projects'."""

from __future__ import annotations

import uuid
from datetime import datetime

import pytest
from sqlalchemy.orm import Session, sessionmaker

import tripl.worker.app  # noqa: F401  (registers the tasks first)
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.project import Project
from tripl.worker.tasks.alerts import send_weekly_plan_digest

_DIGEST = "tripl.worker.tasks.alerts_digest"


@pytest.mark.parametrize("broken", ["Alpha", "Beta", "Gamma"])
def test_a_failed_build_costs_only_its_own_project(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    broken: str,
) -> None:
    with sync_session_factory() as session:
        for name in ("Alpha", "Beta", "Gamma"):
            project = Project(
                id=uuid.uuid4(), name=name, slug=name.lower(), description="", is_demo=False
            )
            session.add(project)
            session.flush()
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

    monkeypatch.setattr(f"{_DIGEST}._build_plan_digest_message", build)
    monkeypatch.setattr(f"{_DIGEST}._send_digest_to_destination", send)

    result = send_weekly_plan_digest.run()

    healthy = [name for name in ("Alpha", "Beta", "Gamma") if name != broken]
    assert built == ["Alpha", "Beta", "Gamma"], "one build per project"
    assert reached == [f"{name} {index}" for name in healthy for index in (1, 2)]
    assert result == {"destinations_checked": 6, "sent": 4, "failed": 2}
