"""A ``direct_edit`` policy holds every route that changes the main plan.

Most plan routes meet it through ``BranchIdDep``. Accepting a drift and the
photo routes write main without that dependency, so they are exercised here one
by one, and the route audit keeps the list of such routes complete.
"""

from collections.abc import Awaitable, Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.api import deps
from tripl.config import settings
from tripl.core.plan_policy import PlanPolicyContext, PolicyViolation
from tripl.extensions import Extension, override_extensions
from tripl.models.plan_branch import BranchKind, PlanBranch
from tripl.models.property_drift import PropertyDrift
from tripl.models.schema_drift import SchemaDrift
from tripl.models.variable_value_drift import VariableValueDrift
from tripl.services.plan.plan_revision_service import build_plan_snapshot, plan_snapshot_hash
from tripl.storage.photo_storage import reset_photo_storage
from tripl.tests._project_ids import project_id_by_slug
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_rbac import iter_api_routes

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
_FIGMA = {"url": "https://www.figma.com/design/abc/Flow", "title": "Flow"}

_DRIFT_ACCEPTS = {
    "event_types.apply_schema_drift_action",
    "variables.apply_property_drift_action",
    "variables.apply_value_drift_action",
}
_PHOTO_WRITES = {
    "event_photos.upload_event_photo",
    "event_photos.attach_figma_spec",
    "event_photos.reorder_event_photos",
    "event_photos.delete_event_photo",
}
# Discussion, not plan content.
_PHOTO_COMMENTS = {
    "event_photos.create_photo_comment",
    "event_photos.delete_photo_comment",
}
_PLAN_ROUTERS = {
    "event_photos",
    "event_types",
    "events",
    "fields",
    "meta_fields",
    "relations",
    "variables",
}


class _ProtectedMain(Extension):
    name = "protected-main"

    def __init__(self) -> None:
        self.contexts: list[PlanPolicyContext] = []

    async def plan_policy_violations(
        self, session: AsyncSession, context: PlanPolicyContext
    ) -> Sequence[PolicyViolation]:
        self.contexts.append(context)
        if context.phase != "direct_edit":
            return ()
        return [PolicyViolation(rule="protected_main", message="Main is protected.")]


class _Plan:
    """A project whose main holds one event, one field and one property."""

    def __init__(self, slug: str, type_id: str, event_id: str, variable_id: str) -> None:
        self.slug = slug
        self.type_id = type_id
        self.event_id = event_id
        self.variable_id = variable_id


async def _created(call: Awaitable[Response]) -> str:
    response = await call
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def _seed(client: AsyncClient, slug: str) -> _Plan:
    base = f"/api/v1/projects/{slug}"
    await _created(client.post("/api/v1/projects", json={"name": slug, "slug": slug}))
    type_id = await _created(
        client.post(f"{base}/event-types", json={"name": "track", "display_name": "Track"})
    )
    await _created(
        client.post(
            f"{base}/event-types/{type_id}/fields",
            json={"name": "payload", "display_name": "Payload", "field_type": "json"},
        )
    )
    event_id = await _created(
        client.post(f"{base}/events", json={"event_type_id": type_id, "name": "purchase"})
    )
    variable_id = await _created(
        client.post(
            f"{base}/properties",
            json={"name": "amount", "variable_type": "number", "bindings": ["payload.amount"]},
        )
    )
    return _Plan(slug, type_id, event_id, variable_id)


async def _main_hash(slug: str) -> str:
    project_id = await project_id_by_slug(slug)
    async with TestSessionLocal() as session:
        main_id = await session.scalar(
            select(PlanBranch.id).where(
                PlanBranch.project_id == project_id, PlanBranch.kind == BranchKind.main.value
            )
        )
        assert main_id is not None
        return plan_snapshot_hash(await build_plan_snapshot(session, project_id, branch_id=main_id))


def _assert_refused(response: Response) -> None:
    assert response.status_code == 409, response.text
    assert [v["rule"] for v in response.json()["policy_violations"]] == ["protected_main"]


def test_every_main_plan_write_route_meets_the_policy() -> None:
    """A new write route in a plan router carries ``BranchIdDep`` or is listed above."""

    def calls(dependant: Any) -> set[Any]:
        found = {sub.call for sub in dependant.dependencies}
        return found.union(*(calls(sub) for sub in dependant.dependencies))

    seen: set[str] = set()
    without_branch: set[str] = set()
    for path, route in iter_api_routes():
        module = route.endpoint.__module__
        router = module.removeprefix("tripl.api.v1.")
        dependencies = calls(route.dependant)
        if (
            router not in _PLAN_ROUTERS
            or "{slug}" not in path
            or (route.methods or set()) <= {"GET", "HEAD"}
            or not dependencies & deps.WRITE_GATES
        ):
            continue
        seen.add(router)
        if deps.get_branch_id_override not in dependencies:
            without_branch.add(f"{router}.{route.endpoint.__name__}")
    assert seen == _PLAN_ROUTERS
    assert without_branch == _DRIFT_ACCEPTS | _PHOTO_WRITES | _PHOTO_COMMENTS


async def _drift_action_url(plan: _Plan, kind: str) -> str:
    """Store one open drift of ``kind``; the URL that acts on it."""
    project_id = await project_id_by_slug(plan.slug)
    drift: SchemaDrift | PropertyDrift | VariableValueDrift
    if kind == "schema":
        drift = SchemaDrift(
            event_type_id=UUID(plan.type_id), field_name="payload", drift_type="missing_field"
        )
        path = "event-types/drifts/{}/actions"
    elif kind == "property":
        drift = PropertyDrift(
            project_id=project_id,
            variable_id=UUID(plan.variable_id),
            event_id=UUID(plan.event_id),
            kind="new_property",
            detail={"presence_rate": 0.3},
        )
        path = "properties/property-drifts/{}/action"
    else:
        drift = VariableValueDrift(
            project_id=project_id,
            variable_id=UUID(plan.variable_id),
            event_id=UUID(plan.event_id),
            observed_values=["42"],
        )
        path = "properties/drifts/{}/action"
    async with TestSessionLocal() as session:
        session.add(drift)
        await session.commit()
        drift_id = drift.id
    return f"/api/v1/projects/{plan.slug}/{path.format(drift_id)}"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["schema", "property", "value"])
async def test_a_protected_main_refuses_accepting_a_drift_and_nothing_else(
    client: AsyncClient, kind: str
) -> None:
    plan = await _seed(client, f"pm-drift-{kind}")
    url = await _drift_action_url(plan, kind)
    before = await _main_hash(plan.slug)
    policy = _ProtectedMain()

    with override_extensions([policy]):
        _assert_refused(await client.post(url, json={"action": "accept"}))
        assert await _main_hash(plan.slug) == before
        (context,) = policy.contexts
        assert context.project_slug == plan.slug
        assert context.branch_id is None
        assert context.actor_id is not None

        until = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        for body in (
            {"action": "snooze", "snoozed_until": until},
            {"action": "false_positive"},
            {"action": "reopen"},
        ):
            triaged = await client.post(url, json=body)
            assert triaged.status_code == 200, triaged.text
        assert len(policy.contexts) == 1

    accepted = await client.post(url, json={"action": "accept"})
    assert accepted.status_code == 200, accepted.text


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["schema", "property", "value"])
async def test_only_accepting_a_drift_holds_mains_row(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    plan = await _seed(client, f"pm-lock-{kind}")
    url = await _drift_action_url(plan, kind)
    held: list[UUID] = []

    async def hold(_session: AsyncSession, project_id: UUID) -> None:
        held.append(project_id)

    monkeypatch.setattr(deps, "hold_main_plan_for_write", hold)
    # SQLite has no row locks, so the dependency would skip the call.
    monkeypatch.setattr(deps, "locks_rows", lambda _session: True)

    assert (await client.post(url, json={"action": "false_positive"})).status_code == 200
    assert held == []
    assert (await client.post(url, json={"action": "accept"})).status_code == 200
    assert held == [await project_id_by_slug(plan.slug)]


@pytest.fixture
def local_photos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(settings, "photo_storage_backend", "local")
    monkeypatch.setattr(settings, "photo_local_dir", str(tmp_path))
    reset_photo_storage()
    yield tmp_path
    reset_photo_storage()


def _photo_writes(
    client: AsyncClient, url: str, photo_id: str
) -> dict[str, Callable[[], Awaitable[Response]]]:
    """Each photo write, the delete last."""
    return {
        "event_photos.upload_event_photo": lambda: client.post(
            url, files={"file": ("shot.png", _PNG, "image/png")}
        ),
        "event_photos.attach_figma_spec": lambda: client.post(f"{url}/figma", json=_FIGMA),
        "event_photos.reorder_event_photos": lambda: client.patch(
            f"{url}/reorder", json={"photo_ids": [photo_id]}
        ),
        "event_photos.delete_event_photo": lambda: client.delete(f"{url}/{photo_id}"),
    }


@pytest.mark.asyncio
async def test_a_protected_main_refuses_photo_writes_but_not_discussion_or_branches(
    client: AsyncClient, local_photos: Path
) -> None:
    plan = await _seed(client, "pm-photos")
    base = f"/api/v1/projects/{plan.slug}"
    url = f"{base}/events/{plan.event_id}/photos"
    photo_id = await _created(client.post(f"{url}/figma", json=_FIGMA))
    branch_id = await _created(client.post(f"{base}/branches", json={"name": "feature"}))
    listed = await client.get(f"{base}/events?branch={branch_id}")
    branch_url = f"{base}/events/{listed.json()['items'][0]['id']}/photos"
    before = await _main_hash(plan.slug)

    with override_extensions([_ProtectedMain()]):
        writes = _photo_writes(client, url, photo_id)
        assert set(writes) == _PHOTO_WRITES
        for write in writes.values():
            _assert_refused(await write())
        assert await _main_hash(plan.slug) == before
        assert [p for p in local_photos.rglob("*") if p.is_file()] == []

        comment_id = await _created(
            client.post(f"{url}/{photo_id}/comments", json={"body": "looks off"})
        )
        removed = await client.delete(f"{url}/{photo_id}/comments/{comment_id}")
        assert removed.status_code == 204, removed.text

        attached = await client.post(f"{branch_url}/figma", json=_FIGMA)
        assert attached.status_code == 201, attached.text

    for name, write in _photo_writes(client, url, photo_id).items():
        if name == "event_photos.reorder_event_photos":
            continue  # must list every photo, and the writes before it added two
        done = await write()
        assert done.status_code in {201, 204}, (name, done.text)


@pytest.mark.asyncio
async def test_an_unknown_event_is_404_not_a_policy_refusal(client: AsyncClient) -> None:
    plan = await _seed(client, "pm-missing")
    with override_extensions([_ProtectedMain()]):
        response = await client.post(
            f"/api/v1/projects/{plan.slug}/events/{uuid4()}/photos/figma", json=_FIGMA
        )
    assert response.status_code == 404, response.text
