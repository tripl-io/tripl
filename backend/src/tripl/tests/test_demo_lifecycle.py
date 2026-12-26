"""Demo identity + atomic lifecycle.

Covers demo identity metadata, provisioning atomicity (a failed seed leaves no
visible demo), demo-warehouse DataSource ownership/cleanup, and reset-in-place. The
full owner/editor/viewer permission matrix and browser E2E live elsewhere.
"""

import logging
import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.config import settings
from tripl.models.data_source import DataSource, DBType
from tripl.models.event_type import EventType
from tripl.models.project import Project
from tripl.services.demo import demo_service
from tripl.services.projects import project_service
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.demo import provision as demo_provision_runner


def _aware(value: str) -> datetime:
    # SQLite drops the offset of an aware column; the API may then serialize naive.
    stamp = datetime.fromisoformat(value)
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)


async def _project_for_slug(session: AsyncSession, slug: str) -> Project:
    return (await session.execute(select(Project).where(Project.slug == slug))).scalar_one()


@pytest.mark.asyncio
async def test_demo_has_explicit_identity(client: AsyncClient) -> None:
    resp = await client.post("/api/v1/projects/demo")
    assert resp.status_code == 202
    data = resp.json()

    # Identity is explicit metadata, not slug/host/name convention.
    assert data["is_demo"] is True
    assert data["generation_status"] == "ready"
    assert data["demo_recipe_version"] == demo_service.DEMO_RECIPE_VERSION
    assert data["demo_seeded_at"] is not None
    # Freshness comes from the demo's newest collection, not the seed time — the
    # latter is floored to the hour (the replay's bucket grid), so it would report
    # a brand-new demo as up to an hour stale. The provisioning's own collections
    # stamp it, so a fresh demo already reads as just updated.
    assert data["demo_last_tick_at"] is not None
    assert _aware(data["demo_last_tick_at"]) >= _aware(data["demo_seeded_at"])
    # Provenance: the owner who created it is recorded.
    assert data["created_by_user_id"] is not None


@pytest.mark.asyncio
async def test_demo_data_source_is_scoped_to_project(client: AsyncClient) -> None:
    resp = await client.post("/api/v1/projects/demo")
    slug = resp.json()["slug"]

    async with TestSessionLocal() as session:
        project = await _project_for_slug(session, slug)
        sources = (
            (await session.execute(select(DataSource).where(DataSource.project_id == project.id)))
            .scalars()
            .all()
        )

    # Exactly one demo warehouse source, owned by (scoped to) this demo project.
    assert len(sources) == 1
    assert sources[0].project_id == project.id
    assert sources[0].db_type == DBType.demo


@pytest.mark.asyncio
async def test_delete_removes_owned_source_and_spares_real_ones(client: AsyncClient) -> None:
    # A real, workspace-global data source (project_id IS NULL) must survive a
    # demo delete; only the demo's owned warehouse source is removed.
    real_source_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(
            DataSource(
                id=real_source_id,
                project_id=None,
                name="Real warehouse",
                db_type="clickhouse",
                host="real.example.com",
                port=8123,
                database_name="analytics",
            )
        )
        await session.commit()

    resp = await client.post("/api/v1/projects/demo")
    slug = resp.json()["slug"]

    del_resp = await client.delete(f"/api/v1/projects/demo/{slug}")
    assert del_resp.status_code == 204

    async with TestSessionLocal() as session:
        project = (
            await session.execute(select(Project).where(Project.slug == slug))
        ).scalar_one_or_none()
        assert project is None  # demo gone
        real = await session.get(DataSource, real_source_id)
        assert real is not None  # real workspace source untouched
        leaked = (
            (
                await session.execute(
                    select(DataSource).where(DataSource.name.like("Demo warehouse%"))
                )
            )
            .scalars()
            .all()
        )
        assert leaked == []  # no orphaned demo warehouse source


@pytest.mark.asyncio
async def test_injected_seed_failure_leaves_no_visible_demo(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("injected seed failure")

    monkeypatch.setattr(demo_provision_runner, "_seed_demo_content", _boom)

    resp = await client.post("/api/v1/projects/demo")
    # The seed runs on the worker: the request itself was accepted.
    assert resp.status_code == 202
    assert resp.json()["generation_status"] == "failed"

    # The failed demo is hidden from the normal project list...
    list_resp = await client.get("/api/v1/projects")
    assert list_resp.status_code == 200
    assert all(not p["is_demo"] for p in list_resp.json())

    # ...its partial seed rolled back (no event types), and it is marked failed.
    async with TestSessionLocal() as session:
        demos = (
            (await session.execute(select(Project).where(Project.is_demo.is_(True))))
            .scalars()
            .all()
        )
        assert len(demos) == 1
        failed = demos[0]
        assert failed.generation_status == "failed"
        assert failed.generation_error  # safe, non-empty summary
        event_types = (
            (await session.execute(select(EventType).where(EventType.project_id == failed.id)))
            .scalars()
            .all()
        )
        assert event_types == []


@pytest.mark.asyncio
async def test_provision_failure_logs_traceback_and_request_id(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A failed seed must be diagnosable: the warning carries the traceback
    # (exc_info), the per-request id, and the failing detail — not a bare
    # error=<ExceptionType>.
    async def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("injected seed failure")

    monkeypatch.setattr(demo_provision_runner, "_seed_demo_content", _boom)

    request_id = "demo-seed-correlation-1"
    with caplog.at_level(logging.WARNING, logger="tripl.worker.demo.provision"):
        resp = await client.post(
            "/api/v1/projects/demo", headers={settings.request_id_header: request_id}
        )
    # The seed runs on the worker: the request itself was accepted.
    assert resp.status_code == 202
    assert resp.json()["generation_status"] == "failed"

    failures = [
        r for r in caplog.records if demo_service.DEMO_PROVISION_FAILED_EVENT in r.getMessage()
    ]
    assert failures, "expected a demo.provision.failed warning"
    record = failures[0]
    assert record.exc_info is not None  # full traceback attached for debugging
    message = record.getMessage()
    # The seed ran on the worker, yet the line names the request that started it.
    assert f"request_id={request_id}" in message
    assert "injected seed failure" in message  # underlying detail surfaced


@pytest.mark.asyncio
async def test_reset_reprovisions_in_place(client: AsyncClient) -> None:
    resp = await client.post("/api/v1/projects/demo")
    slug = resp.json()["slug"]
    original_creator = resp.json()["created_by_user_id"]

    reset_resp = await client.post(f"/api/v1/projects/demo/{slug}/reset")
    assert reset_resp.status_code == 200
    data = reset_resp.json()

    # Same slug (stable URL), still a ready demo, creator preserved.
    assert data["slug"] == slug
    assert data["is_demo"] is True
    assert data["generation_status"] == "ready"
    assert data["created_by_user_id"] == original_creator

    # Content is present again after the reset.
    events_resp = await client.get(f"/api/v1/projects/{slug}/events")
    items = events_resp.json()
    items = items["items"] if isinstance(items, dict) else items
    assert len(items) > 0


@pytest.mark.asyncio
async def test_a_reset_that_cannot_replace_the_demo_leaves_it_untouched(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reset that dies before its replacement exists must not cost the user their demo.

    The purge of the old demo and the replacement shell share one transaction, so
    a failure there rolls back to the original exactly.
    """
    created = await client.post("/api/v1/projects/demo")
    slug = created.json()["slug"]

    before = await client.get(f"/api/v1/projects/{slug}/events")
    before_items = before.json()["items"]
    assert before_items, "the demo should be populated before the reset"

    async def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("injected purge failure")

    monkeypatch.setattr(project_service, "purge_project_rows", _boom)

    reset = await client.post(f"/api/v1/projects/demo/{slug}/reset")
    assert reset.status_code == 500
    assert "left unchanged" in reset.json()["detail"]

    # The original demo survived: same slug, still ready, still populated.
    project = await client.get(f"/api/v1/projects/{slug}")
    assert project.status_code == 200
    assert project.json()["id"] == created.json()["id"]
    assert project.json()["generation_status"] == "ready"
    after = await client.get(f"/api/v1/projects/{slug}/events")
    assert len(after.json()["items"]) == len(before_items)

    # ...and the failed attempt left no second, hidden demo shell behind.
    async with TestSessionLocal() as session:
        demos = (
            (await session.execute(select(Project).where(Project.is_demo.is_(True))))
            .scalars()
            .all()
        )
        assert [demo.slug for demo in demos] == [slug]


@pytest.mark.asyncio
async def test_a_reset_whose_seed_fails_leaves_a_failed_shell_under_the_same_name(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reset seeds on the worker, like a create: its seed failing is a failed demo.

    The old demo is gone by then (the replacement shell took its place), so what
    is left is what a failed create leaves — a ``failed`` shell, under the demo's
    slug and name, that its creator can still read and reset again — never a
    half-seeded demo.
    """
    created = (await client.post("/api/v1/projects/demo")).json()
    slug = created["slug"]

    async def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("injected reset seed failure")

    monkeypatch.setattr(demo_provision_runner, "_seed_demo_content", _boom)

    reset = await client.post(f"/api/v1/projects/demo/{slug}/reset")
    assert reset.status_code == 200, reset.text
    data = reset.json()
    assert data["generation_status"] == "failed"
    assert data["generation_error"]
    assert (data["slug"], data["name"]) == (slug, created["name"])
    assert data["id"] != created["id"]

    project = await client.get(f"/api/v1/projects/{slug}")
    assert project.status_code == 200
    assert project.json()["generation_status"] == "failed"

    async with TestSessionLocal() as session:
        demos = (
            (await session.execute(select(Project).where(Project.is_demo.is_(True))))
            .scalars()
            .all()
        )
        assert [demo.slug for demo in demos] == [slug]
        event_types = (
            (await session.execute(select(EventType).where(EventType.project_id == demos[0].id)))
            .scalars()
            .all()
        )
        assert event_types == []


@pytest.mark.asyncio
async def test_kill_switch_gates_reset_as_well_as_create(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEMO_ENABLED=false must stop reset too, and still allow delete.

    Reset re-provisions a demo from scratch, so leaving it ungated meant the
    documented kill switch could be flipped off while a full re-seed stayed one
    click away. Delete stays available on purpose, so a workspace
    is never stuck with a demo it cannot remove.
    """
    created = await client.post("/api/v1/projects/demo")
    slug = created.json()["slug"]

    monkeypatch.setattr(settings, "demo_enabled", False)

    # Provisioning is off: neither a new demo nor a re-seed of the existing one.
    assert (await client.post("/api/v1/projects/demo")).status_code == 403
    assert (await client.post(f"/api/v1/projects/demo/{slug}/reset")).status_code == 403

    # ...but the existing demo can still be removed.
    assert (await client.delete(f"/api/v1/projects/demo/{slug}")).status_code == 204


@pytest.mark.asyncio
async def test_reset_rejects_non_demo_project(client: AsyncClient) -> None:
    create = await client.post(
        "/api/v1/projects",
        json={"name": "Real", "slug": "real-proj", "description": ""},
    )
    assert create.status_code == 201
    reset = await client.post("/api/v1/projects/demo/real-proj/reset")
    assert reset.status_code == 404


@pytest.mark.asyncio
async def test_demo_lifecycle_requires_auth(anon_client: AsyncClient) -> None:
    assert (await anon_client.post("/api/v1/projects/demo")).status_code == 401
    assert (await anon_client.post("/api/v1/projects/demo/x/reset")).status_code == 401
    assert (await anon_client.delete("/api/v1/projects/demo/x")).status_code == 401


@pytest.mark.asyncio
async def test_ordinary_project_cannot_select_the_demo_source(client: AsyncClient) -> None:
    # The demo's warehouse source belongs to its demo project. An ordinary
    # project must not be able to point a scan/preview at it.
    demo = await client.post("/api/v1/projects/demo")
    demo_slug = demo.json()["slug"]
    async with TestSessionLocal() as session:
        warehouse = (
            await session.execute(select(DataSource).where(DataSource.db_type == DBType.demo))
        ).scalar_one()
    warehouse_id = str(warehouse.id)

    create = await client.post(
        "/api/v1/projects",
        json={"name": "Real", "slug": "ordinary-proj", "description": ""},
    )
    assert create.status_code == 201

    payload = {
        "data_source_id": warehouse_id,
        "name": "borrowed",
        "base_query": "SELECT * FROM events",
    }
    scan = await client.post("/api/v1/projects/ordinary-proj/scans", json=payload)
    assert scan.status_code == 422, scan.text

    preview = await client.post(
        "/api/v1/projects/ordinary-proj/scans/preview",
        json={"data_source_id": warehouse_id, "base_query": "SELECT * FROM events"},
    )
    assert preview.status_code == 422, preview.text

    # The demo project that owns it can still use it.
    own = await client.post(
        f"/api/v1/projects/{demo_slug}/scans",
        json=payload,
    )
    assert own.status_code == 201, own.text


@pytest.mark.asyncio
async def test_unreachable_worker_marks_the_shell_failed(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No broker means no seed: the shell must not sit in ``seeding`` forever.
    async def _no_broker(*args: object, **kwargs: object) -> None:
        raise ConnectionError("broker down")

    monkeypatch.setattr(demo_service, "enqueue_demo_seed", _no_broker)

    resp = await client.post("/api/v1/projects/demo")
    assert resp.status_code == 503

    async with TestSessionLocal() as session:
        demos = (
            (await session.execute(select(Project).where(Project.is_demo.is_(True))))
            .scalars()
            .all()
        )
        assert len(demos) == 1
        assert demos[0].generation_status == "failed"
        assert demos[0].generation_error


async def _event_type_count(project_id: uuid.UUID) -> int:
    async with TestSessionLocal() as session:
        rows = await session.execute(select(EventType.id).where(EventType.project_id == project_id))
        return len(rows.all())


@pytest.mark.asyncio
async def test_a_redelivered_seed_task_changes_nothing(client: AsyncClient) -> None:
    # Celery may deliver a task twice; the second run must find no seeding shell.
    resp = await client.post("/api/v1/projects/demo")
    assert resp.json()["generation_status"] == "ready"
    project_id = uuid.UUID(resp.json()["id"])
    before = await _event_type_count(project_id)
    assert before > 0

    async with TestSessionLocal() as session:
        outcome = await demo_provision_runner.finish_demo_provision(session, project_id)

    assert outcome == "skipped"
    assert await _event_type_count(project_id) == before


def test_seed_task_binds_the_creating_request_id(monkeypatch: pytest.MonkeyPatch) -> None:
    from tripl.context import current_request_id
    from tripl.worker.tasks import demo_provision

    seen: list[str | None] = []

    def _fake_run(fn: object) -> str:
        seen.append(current_request_id())
        return "ready"

    monkeypatch.setattr(demo_provision, "run_in_worker_session", _fake_run)
    demo_provision.seed_demo_project(str(uuid.uuid4()), "req-123")
    demo_provision.seed_demo_project(str(uuid.uuid4()))
    assert seen == ["req-123", None]


# Another build's stamp: the recipe before and after this one, derived so a
# recipe bump never turns one of them into the current version.
_OTHER_BUILD_RECIPES = [
    str(int(demo_service.DEMO_RECIPE_VERSION) - 1),
    str(int(demo_service.DEMO_RECIPE_VERSION) + 1),
    None,
]


@pytest.mark.asyncio
@pytest.mark.parametrize("shell_recipe", _OTHER_BUILD_RECIPES, ids=["older", "newer", "unstamped"])
async def test_promotion_stamps_the_recipe_the_worker_seeded(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, shell_recipe: str | None
) -> None:
    # In a mixed-image rolling deploy the web that creates the shell and the
    # worker that seeds it can be of different builds. The ready demo must say
    # which recipe built its content, i.e. the seeding worker's, not the
    # creator's.
    queued: list[uuid.UUID] = []

    async def _hold(_session: AsyncSession, project_id: uuid.UUID, _rid: str | None) -> None:
        queued.append(project_id)

    async def _nothing(_session: AsyncSession, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(demo_service, "enqueue_demo_seed", _hold)
    monkeypatch.setattr(demo_provision_runner, "_seed_demo_content", _nothing)

    resp = await client.post("/api/v1/projects/demo")
    assert resp.status_code == 202, resp.text
    assert resp.json()["generation_status"] == "seeding"
    # The shell carries its creator's recipe while it seeds, so a pool can
    # count it toward its own build.
    assert resp.json()["demo_recipe_version"] == demo_service.DEMO_RECIPE_VERSION
    (project_id,) = queued

    async with TestSessionLocal() as session:
        shell = await session.get(Project, project_id)
        assert shell is not None
        shell.demo_recipe_version = shell_recipe  # stamped by a web of another build
        await session.commit()

    async with TestSessionLocal() as session:
        assert await demo_provision_runner.finish_demo_provision(session, project_id) == "ready"

    async with TestSessionLocal() as session:
        ready = await session.get(Project, project_id)
        assert ready is not None
        assert ready.generation_status == "ready"
        assert ready.demo_recipe_version == demo_service.DEMO_RECIPE_VERSION
