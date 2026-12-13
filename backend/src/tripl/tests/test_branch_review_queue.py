"""``GET /me/branch-reviews``: the plan-branch reviews waiting on the caller.

Rows are seeded straight into the database (a branch, its reviewers, the
``branch_review_requested`` notifications a submit writes) so each case pins one
rule of the queue without driving the whole review workflow.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from tripl.models.notification import Notification
from tripl.models.organization import DEFAULT_ORG_ID, Organization, OrganizationMember
from tripl.models.plan_branch import BranchKind, BranchStatus, PlanBranch
from tripl.models.plan_branch_approval import PlanBranchApproval
from tripl.models.plan_branch_reviewer import PlanBranchReviewer
from tripl.models.project import Project
from tripl.models.user import User
from tripl.tests._members import add_member
from tripl.tests.conftest import TestSessionLocal

URL = "/api/v1/me/branch-reviews"
NOW = datetime.now(UTC)


@pytest.fixture
async def client(client: AsyncClient) -> AsyncClient:
    """The first registered user owns the organization and sees every project; the
    queue's visibility rules need a plain member, whose roles come from project rows."""
    async with TestSessionLocal() as session:
        await session.execute(
            update(OrganizationMember)
            .where(OrganizationMember.user_id == await _me())
            .values(role="member")
        )
        await session.commit()
    return client


async def _me() -> uuid.UUID:
    async with TestSessionLocal() as session:
        user_id = await session.scalar(select(User.id).where(User.email == "test@example.com"))
    assert user_id is not None
    return user_id


async def _user(email: str, name: str = "Author") -> uuid.UUID:
    user_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(User(id=user_id, email=email, name=name, password_hash="!seed"))
        await session.flush()
        session.add(
            OrganizationMember(organization_id=DEFAULT_ORG_ID, user_id=user_id, role="member")
        )
        await session.commit()
    return user_id


async def _project(
    slug: str, *, role: str | None = "editor", org_id: uuid.UUID = DEFAULT_ORG_ID
) -> uuid.UUID:
    project_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(Project(id=project_id, name=slug.title(), slug=slug, organization_id=org_id))
        await session.commit()
    if role is not None:
        async with TestSessionLocal() as session:
            await add_member(session, project_id, await _me(), role)
    return project_id


async def _branch(
    project_id: uuid.UUID,
    name: str,
    *,
    status: str = BranchStatus.ready_for_review.value,
    author: uuid.UUID | None = None,
    reviewers: dict[uuid.UUID, datetime] | None = None,
    requested: dict[uuid.UUID, datetime] | None = None,
    kind: str = BranchKind.working.value,
) -> uuid.UUID:
    """A branch; ``reviewers`` maps user -> when added, ``requested`` user -> a submit's row."""
    branch_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(
            PlanBranch(
                id=branch_id,
                project_id=project_id,
                name=name,
                kind=kind,
                status=status,
                created_by=author,
            )
        )
        await session.flush()
        for user_id, added in (reviewers or {}).items():
            session.add(PlanBranchReviewer(branch_id=branch_id, user_id=user_id, created_at=added))
        for user_id, at in (requested or {}).items():
            session.add(_note(project_id, branch_id, user_id, at, "/branches/x"))
        await session.commit()
    return branch_id


def _note(
    project_id: uuid.UUID, branch_id: uuid.UUID, user_id: uuid.UUID, at: datetime, url: str
) -> Notification:
    return Notification(
        user_id=user_id,
        project_id=project_id,
        kind="branch_review_requested",
        entity_type="branch",
        entity_id=branch_id,
        title="asked",
        url=url,
        created_at=at,
    )


async def _queue(client: AsyncClient, **params: int) -> dict[str, Any]:
    resp = await client.get(URL, params=params)
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    return body


@pytest.mark.asyncio
async def test_lists_oldest_request_first_with_project_author_and_wait(
    client: AsyncClient,
) -> None:
    me = await _me()
    author = await _user("author@example.com", "Ada")
    shop = await _project("shop")
    docs = await _project("docs", role="viewer")
    newer = await _branch(shop, "newer", author=author, reviewers={me: NOW - timedelta(days=1)})
    older = await _branch(docs, "older", author=author, reviewers={me: NOW - timedelta(days=5)})
    body = await _queue(client)
    assert [item["branch_id"] for item in body["items"]] == [str(older), str(newer)]
    assert body["total"] == 2
    first = body["items"][0]
    assert first["project_slug"] == "docs"
    assert first["project_name"] == "Docs"
    assert first["branch_name"] == "older"
    assert first["status"] == "ready_for_review"
    assert first["author"]["name"] == "Ada"
    assert 5 * 86400 - 120 <= first["waiting_seconds"] <= 5 * 86400 + 3600
    # A viewer may be asked to review but cannot approve; an editor can.
    assert first["can_approve"] is False
    assert body["items"][1]["can_approve"] is True


@pytest.mark.asyncio
async def test_a_resubmit_refreshes_requested_at_and_a_reminder_does_not(
    client: AsyncClient,
) -> None:
    me = await _me()
    project = await _project("resubmit")
    branch = await _branch(
        project,
        "b",
        reviewers={me: NOW - timedelta(days=10)},
        requested={me: NOW - timedelta(days=2)},
    )
    async with TestSessionLocal() as session:
        # A reminder written a minute ago must not make the request look fresh.
        session.add(_note(project, branch, me, NOW - timedelta(minutes=1), "/b?review_reminder=1"))
        await session.commit()
    item = (await _queue(client))["items"][0]
    assert 2 * 86400 - 120 <= item["waiting_seconds"] <= 2 * 86400 + 3600


@pytest.mark.asyncio
async def test_excludes_what_is_not_waiting_on_me(client: AsyncClient) -> None:
    me = await _me()
    other = await _user("other@example.com")
    project = await _project("filters")
    since = {me: NOW - timedelta(days=1)}
    waiting = await _branch(project, "waiting", author=other, reviewers=since)
    approved_by_other = await _branch(
        project, "approved-by-other", status="approved", author=other, reviewers=since
    )
    for status in ("draft", "changes_requested", "merged", "closed"):
        await _branch(project, status, status=status, author=other, reviewers=since)
    await _branch(project, "my-own", author=me, reviewers=since)
    await _branch(project, "not-asked", author=other, reviewers={other: NOW})
    approved_by_me = await _branch(project, "approved-by-me", status="approved", reviewers=since)
    main = await _branch(project, "main-like", kind=BranchKind.main.value, reviewers=since)
    assert main
    async with TestSessionLocal() as session:
        session.add(PlanBranchApproval(branch_id=approved_by_me, user_id=me, plan_hash="x"))
        await session.commit()
    body = await _queue(client)
    assert {item["branch_id"] for item in body["items"]} == {
        str(waiting),
        str(approved_by_other),
    }
    assert {item["status"] for item in body["items"]} == {"ready_for_review", "approved"}


@pytest.mark.asyncio
async def test_removed_reviewer_and_ex_member_do_not_see_the_branch(client: AsyncClient) -> None:
    me = await _me()
    other = await _user("other@example.com")
    left = await _project("left", role=None)
    kept = await _project("kept")
    await _branch(left, "ex-member", author=other, reviewers={me: NOW - timedelta(days=4)})
    removed = await _branch(kept, "removed", author=other, reviewers={me: NOW})
    async with TestSessionLocal() as session:
        row = await session.scalar(
            select(PlanBranchReviewer).where(PlanBranchReviewer.branch_id == removed)
        )
        assert row is not None
        await session.delete(row)
        await session.commit()
    assert (await _queue(client)) == {"items": [], "total": 0}


@pytest.mark.asyncio
async def test_another_organization_does_not_leak(client: AsyncClient) -> None:
    me = await _me()
    other = await _user("other@example.com")
    foreign_org = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(Organization(id=foreign_org, slug="foreign", name="Foreign"))
        session.add(OrganizationMember(organization_id=foreign_org, user_id=me, role="member"))
        await session.commit()
    foreign = await _project("foreign-shop", org_id=foreign_org)
    await _branch(foreign, "elsewhere", author=other, reviewers={me: NOW - timedelta(days=9)})
    # Someone else's reviews are never mine either.
    shared = await _project("shared")
    await _branch(shared, "theirs", author=me, reviewers={other: NOW - timedelta(days=9)})
    assert (await _queue(client)) == {"items": [], "total": 0}


@pytest.mark.asyncio
async def test_limit_caps_items_but_not_total(client: AsyncClient) -> None:
    me = await _me()
    other = await _user("other@example.com")
    project = await _project("many")
    for index in range(3):
        await _branch(
            project, f"b{index}", author=other, reviewers={me: NOW - timedelta(days=index + 1)}
        )
    body = await _queue(client, limit=2)
    assert len(body["items"]) == 2
    assert body["total"] == 3
    assert (await client.get(URL, params={"limit": 0})).status_code == 422
    assert (await client.get(URL, params={"limit": 201})).status_code == 422


@pytest.mark.asyncio
async def test_a_project_bound_api_key_is_refused(client: AsyncClient) -> None:
    await _project("scoped")
    created = await client.post(
        "/api/v1/me/api-keys", json={"name": "agent", "scope": "read", "project_slug": "scoped"}
    )
    assert created.status_code == 201, created.text
    token = created.json()["token"]
    resp = await client.get(URL, headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_requires_sign_in(anon_client: AsyncClient) -> None:
    assert (await anon_client.get(URL)).status_code == 401
