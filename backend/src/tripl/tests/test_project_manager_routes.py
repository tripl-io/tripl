"""Which project actions take a project manager, and what the refusal says.

A manager is an owner or admin of the project's organization or whoever created
the project (``project_member_service.is_member_manager``); an editor member who
is neither is refused on every one of these routes, each in its own words.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from sqlalchemy import update

from tripl.config import settings
from tripl.models.project import Project
from tripl.tests._members import add_member_by_slug
from tripl.tests._org_roles import _create_project
from tripl.tests._people import People
from tripl.tests.conftest import TestSessionLocal

API = "/api/v1"


@pytest.fixture
async def people() -> AsyncIterator[People]:
    crowd = People()
    for name in ("boss", "creator", "editor"):
        await crowd.register(name)
    yield crowd
    await crowd.aclose()


@pytest.mark.parametrize(
    ("method", "path", "body", "is_demo", "detail"),
    [
        (
            "PATCH",
            "/projects/shop",
            {"name": "Renamed"},
            False,
            "Only the project creator or an owner can edit this project",
        ),
        (
            "POST",
            "/projects/demo/shop/reset",
            None,
            True,
            "Only the demo creator or an owner can manage this demo",
        ),
        (
            "DELETE",
            "/projects/demo/shop",
            None,
            True,
            "Only the demo creator or an owner can manage this demo",
        ),
        (
            "POST",
            "/projects/shop/members",
            {"user_id": "00000000-0000-0000-0000-000000000001", "role": "viewer"},
            False,
            "Only the project creator or an owner can manage members",
        ),
    ],
)
async def test_an_editor_who_did_not_create_the_project_is_refused(
    people: People,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    path: str,
    body: dict[str, str] | None,
    is_demo: bool,
    detail: str,
) -> None:
    monkeypatch.setattr(settings, "demo_enabled", True)
    await _create_project(people["boss"], "shop")
    await add_member_by_slug("shop", "editor@example.com", "editor")
    async with TestSessionLocal() as session:
        await session.execute(
            update(Project)
            .where(Project.slug == "shop")
            .values(is_demo=is_demo, created_by_user_id=people.ids["creator"])
        )
        await session.commit()

    refused = await people["editor"].request(method, f"{API}{path}", json=body)

    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == detail


@pytest.mark.parametrize("manager", ["boss", "creator"])
async def test_the_creator_and_the_organizations_owner_rename_it(
    people: People, manager: str
) -> None:
    await _create_project(people["boss"], "shop")
    await add_member_by_slug("shop", "creator@example.com", "editor")
    async with TestSessionLocal() as session:
        await session.execute(
            update(Project)
            .where(Project.slug == "shop")
            .values(created_by_user_id=people.ids["creator"])
        )
        await session.commit()

    renamed = await people[manager].patch(f"{API}/projects/shop", json={"name": "Renamed"})

    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Renamed"
