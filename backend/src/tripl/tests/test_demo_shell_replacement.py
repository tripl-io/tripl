"""A demo's shell across its replacements: a reset, a failed seed and a re-claimed one.

Each purges the demo and puts an empty shell in its place. They share what
carries over and differ only in the id, the status and the audit rows kept.
"""

from __future__ import annotations

import logging
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.audit_log import AuditLog
from tripl.models.domain_enums import ProjectGenerationStatus
from tripl.models.event_type import EventType
from tripl.models.organization import OrganizationMember
from tripl.models.plan_branch import PlanBranch
from tripl.models.project import Project
from tripl.models.project_member import ProjectMember
from tripl.models.user import User
from tripl.services.demo import demo_service
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.demo import provision as demo_provision


@pytest.fixture(autouse=True)
def _no_op_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _nothing(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(demo_provision, "_seed_demo_content", _nothing)


async def _no_broker(*_args: object, **_kwargs: object) -> None:
    raise ConnectionError("broker down")


async def _add_viewer_and_content(project_id: uuid.UUID) -> uuid.UUID:
    async with TestSessionLocal() as session:
        project = await session.get(Project, project_id)
        assert project is not None
        branch_id = await session.scalar(
            select(PlanBranch.id).where(PlanBranch.project_id == project_id)
        )
        viewer = User(email="demo-viewer@example.com", name="Viewer", password_hash="x")
        session.add(viewer)
        await session.flush()
        session.add_all(
            [
                OrganizationMember(
                    organization_id=project.organization_id, user_id=viewer.id, role="member"
                ),
                ProjectMember(project_id=project_id, user_id=viewer.id, role="viewer"),
                EventType(
                    project_id=project_id,
                    branch_id=branch_id,
                    name="leftover",
                    display_name="Leftover",
                ),
                AuditLog(
                    project_id=project_id,
                    project_slug=project.slug,
                    organization_id=project.organization_id,
                    action="project.reset",
                    target_type="project",
                    target_name="earlier reset",
                ),
            ]
        )
        await session.commit()
        return viewer.id


async def _grants(project_id: uuid.UUID) -> set[tuple[uuid.UUID, str]]:
    async with TestSessionLocal() as session:
        rows = await session.execute(
            select(ProjectMember.user_id, ProjectMember.role).where(
                ProjectMember.project_id == project_id
            )
        )
        return {(user_id, str(role)) for user_id, role in rows}


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["reset", "failed", "seeding"])
async def test_every_replacement_carries_the_same_identity_over(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    created = (await client.post("/api/v1/projects/demo")).json()
    old_id, slug = uuid.UUID(created["id"]), created["slug"]
    viewer_id = await _add_viewer_and_content(old_id)
    grants = await _grants(old_id)
    assert (viewer_id, "viewer") in grants and len(grants) == 2
    async with TestSessionLocal() as session:
        old = await session.get(Project, old_id)
        assert old is not None
        organization_id = old.organization_id

    if how == "reset":

        async def _held(*_args: object, **_kwargs: object) -> None:
            return None

        monkeypatch.setattr(demo_service, "enqueue_demo_seed", _held)
        reset = await client.post(f"/api/v1/projects/demo/{slug}/reset")
        assert reset.status_code in (200, 202), reset.text
    else:
        async with TestSessionLocal() as session:
            await demo_provision._replace_shell(
                session, old_id, ProjectGenerationStatus(how), "boom" if how == "failed" else None
            )

    async with TestSessionLocal() as session:
        shell = (await session.execute(select(Project).where(Project.slug == slug))).scalar_one()
        assert (shell.name, shell.organization_id, str(shell.created_by_user_id)) == (
            created["name"],
            organization_id,
            created["created_by_user_id"],
        )
        # The history fill of the old demo tells a reset by the changed id.
        assert (shell.id == old_id) is (how != "reset")
        assert (shell.generation_status, shell.generation_stage, shell.generation_error) == (
            ("failed", None, "boom") if how == "failed" else ("seeding", "init", None)
        )
        assert (
            await session.scalars(select(EventType).where(EventType.name == "leftover"))
        ).all() == []
        trail = (
            await session.execute(
                select(AuditLog.action, AuditLog.target_name).where(AuditLog.project_id == shell.id)
            )
        ).all()
        assert [tuple(row) for row in trail] == {
            "reset": [("project.reset", created["name"])],
            "failed": [],
            "seeding": [("project.reset", "earlier reset")],
        }[how]
    assert await _grants(shell.id) == grants


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "event"),
    [
        ("/api/v1/projects/demo", demo_service.DEMO_PROVISION_FAILED_EVENT),
        ("/api/v1/projects/demo/{slug}/reset", demo_service.DEMO_RESET_FAILED_EVENT),
    ],
)
async def test_an_unreachable_worker_fails_the_shell_on_create_and_on_reset(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    path: str,
    event: str,
) -> None:
    if "{slug}" in path:
        path = path.format(slug=(await client.post("/api/v1/projects/demo")).json()["slug"])
    monkeypatch.setattr(demo_service, "enqueue_demo_seed", _no_broker)

    with caplog.at_level(logging.WARNING, logger=demo_service.__name__):
        response = await client.post(path)

    assert response.status_code == 503
    async with TestSessionLocal() as session:
        shell = (await session.execute(select(Project).where(Project.is_demo))).scalar_one()
    assert shell.generation_status == "failed"
    assert shell.generation_error == "The worker could not be reached."
    logged = [record.getMessage() for record in caplog.records if event in record.getMessage()]
    assert len(logged) == 1
    assert f"slug={shell.slug}" in logged[0] and "error=enqueue_failed" in logged[0]
    # Its creator can still read the failure.
    assert (await client.get(f"/api/v1/projects/{shell.slug}")).status_code == 200
