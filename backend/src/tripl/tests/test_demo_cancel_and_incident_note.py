"""Demo cancel targets one create, and the history fill keeps a visitor's note."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.alert_correlation_state import AlertCorrelationState
from tripl.models.audit_log import AuditLog
from tripl.models.domain_enums import ProjectGenerationStatus
from tripl.models.project import Project
from tripl.services.demo import demo_service
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.demo import pipeline
from tripl.worker.demo import provision as demo_provision
from tripl.worker.demo.context import DemoContext

_CANCEL = "/api/v1/projects/demo/cancel"
_SEEDING = ProjectGenerationStatus.seeding.value
_READY = ProjectGenerationStatus.ready.value


async def _add_demo(
    client: AsyncClient,
    slug: str,
    *,
    status: str = _SEEDING,
    age_seconds: int = 0,
    reset: bool = False,
    stage: str | None = "init",
) -> None:
    me = (await client.get("/api/v1/auth/me")).json()
    async with TestSessionLocal() as session:
        project = Project(
            name=slug,
            slug=slug,
            is_demo=True,
            generation_status=status,
            generation_stage=stage if status == _SEEDING else None,
            created_by_user_id=uuid.UUID(me["id"]),
            created_at=datetime.now(UTC) - timedelta(seconds=age_seconds),
        )
        session.add(project)
        await session.flush()
        if reset:
            session.add(
                AuditLog(
                    project_id=project.id,
                    action="project.reset",
                    target_type="project",
                    target_id=project.id,
                    target_name=slug,
                )
            )
        await session.commit()


async def _flagged() -> set[str]:
    async with TestSessionLocal() as session:
        rows = await session.scalars(
            select(Project.slug).where(
                Project.generation_stage == demo_service.DEMO_CANCEL_REQUESTED_STAGE
            )
        )
        return set(rows.all())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("demos", "expected", "flagged"),
    [
        pytest.param(
            [("reset", _SEEDING, 0, True)],
            {"cancelled": False, "slug": None, "state": "none"},
            set(),
            id="only-a-reset",
        ),
        pytest.param(
            [("reset", _SEEDING, 0, True), ("create", _SEEDING, 60, False)],
            {"cancelled": True, "slug": "create", "state": "stopped"},
            {"create"},
            id="newer-reset-older-create",
        ),
        pytest.param(
            [("older", _SEEDING, 60, False), ("newer", _SEEDING, 0, False)],
            {"cancelled": True, "slug": "newer", "state": "stopped"},
            {"newer"},
            id="two-creates",
        ),
        pytest.param(
            [("reset", _READY, 0, True)],
            {"cancelled": False, "slug": None, "state": "none"},
            set(),
            id="finished-reset-is-not-a-finished-create",
        ),
    ],
)
async def test_cancel_targets_one_create_and_never_a_reset(
    client: AsyncClient,
    demos: list[tuple[str, str, int, bool]],
    expected: dict[str, object],
    flagged: set[str],
) -> None:
    for slug, status, age, reset in demos:
        await _add_demo(client, slug, status=status, age_seconds=age, reset=reset)

    resp = await client.post(_CANCEL)

    assert resp.json() == expected
    assert await _flagged() == flagged


@pytest.mark.asyncio
@pytest.mark.parametrize("older_stage", [None, "init"])
async def test_a_second_cancel_reaches_the_create_still_running(
    client: AsyncClient, older_stage: str | None
) -> None:
    await _add_demo(client, "older", age_seconds=60, stage=older_stage)
    await _add_demo(client, "newer", stage=demo_service.DEMO_CANCEL_REQUESTED_STAGE)

    second = await client.post(_CANCEL)
    third = await client.post(_CANCEL)

    assert second.json() == {"cancelled": True, "slug": "older", "state": "stopped"}
    assert await _flagged() == {"older", "newer"}
    assert third.json() == {"cancelled": False, "slug": None, "state": "none"}


@pytest.mark.asyncio
async def test_a_cancel_after_the_last_check_still_discards_the_demo(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _no_content(*_args: object, **_kwargs: object) -> None:
        return None

    real_check = demo_provision._raise_if_cancelled
    answers: list[dict[str, object]] = []

    async def _cancel_after_check(session: object, project_id: uuid.UUID) -> None:
        await real_check(session, project_id)  # type: ignore[arg-type]
        answers.append((await client.post(_CANCEL)).json())

    monkeypatch.setattr(demo_provision, "_seed_demo_content", _no_content)
    monkeypatch.setattr(demo_provision, "_raise_if_cancelled", _cancel_after_check)
    await _add_demo(client, "late-cancel")
    async with TestSessionLocal() as session:
        project_id = await session.scalar(select(Project.id).where(Project.slug == "late-cancel"))
        assert project_id is not None
        outcome = await demo_provision.finish_demo_provision(session, project_id)

    assert answers == [{"cancelled": True, "slug": "late-cancel", "state": "stopped"}]
    assert outcome == "cancelled"
    async with TestSessionLocal() as session:
        assert await session.get(Project, project_id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("newest_note", "older_note", "expected"),
    [
        pytest.param(None, None, (pipeline.DEMO_INCIDENT_NOTE, None), id="empty"),
        pytest.param(
            None,
            pipeline.DEMO_INCIDENT_NOTE,
            (pipeline.DEMO_INCIDENT_NOTE, None),
            id="moves-to-newest",
        ),
        pytest.param(
            "mine",
            pipeline.DEMO_INCIDENT_NOTE,
            ("mine", pipeline.DEMO_INCIDENT_NOTE),
            id="visitor-note-on-newest",
        ),
        pytest.param(
            None, "mine", (pipeline.DEMO_INCIDENT_NOTE, "mine"), id="visitor-note-on-older"
        ),
    ],
)
async def test_the_incident_note_never_replaces_a_visitors(
    client: AsyncClient,
    newest_note: str | None,
    older_note: str | None,
    expected: tuple[str | None, str | None],
) -> None:
    await _add_demo(client, "noted", status=_READY)
    now = datetime.now(UTC)
    async with TestSessionLocal() as session:
        project_id = await session.scalar(select(Project.id).where(Project.slug == "noted"))
        assert project_id is not None
        states = [
            AlertCorrelationState(
                project_id=project_id,
                correlation_group_id=uuid.uuid4(),
                note=note,
                last_seen_at=now - timedelta(hours=age),
            )
            for age, note in enumerate((newest_note, older_note))
        ]
        session.add_all(states)
        await session.commit()
        ids = [state.id for state in states]

    async with TestSessionLocal() as session:
        ctx = DemoContext(
            project_id=project_id,
            branch_id=uuid.uuid4(),
            slug="noted",
            now=now,
            seed=1,
            created_by=None,
        )
        await pipeline.note_newest_incident(session, ctx)

    async with TestSessionLocal() as session:
        notes = []
        for state_id in ids:
            state = await session.get(AlertCorrelationState, state_id)
            assert state is not None
            notes.append(state.note)
    assert tuple(notes) == expected
