"""PUT /projects/{slug}/branches/{id}/target-version: who may set the release version, and when."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.audit_log import AuditLog
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_branch_context_main_and_read_only import _signed_in_as
from tripl.tests.test_plan_branches import (
    _approve_and_merge,
    _create_branch,
    _seed_plan,
    _transition,
)


def _url(slug: str, branch_id: str) -> str:
    return f"/api/v1/projects/{slug}/branches/{branch_id}/target-version"


async def _main_id(client: AsyncClient, slug: str) -> str:
    branches = await client.get(f"/api/v1/projects/{slug}/branches")
    return next(b for b in branches.json()["items"] if b["kind"] == "main")["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [None, "submit", "approve"])
async def test_open_branch_takes_a_target_version(client: AsyncClient, action: str | None) -> None:
    await _seed_plan(client, "rtv-open")
    branch_id = await _create_branch(client, "rtv-open")
    if action is not None:
        await _transition(client, "rtv-open", branch_id, "submit")
        if action == "approve":
            await _transition(client, "rtv-open", branch_id, "approve")

    resp = await client.put(_url("rtv-open", branch_id), json={"target_version": "  6.21.0 "})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["target_version"] == "6.21.0"
    assert body["branch_id"] == branch_id
    # No scan records an app version here, so the release cannot have been seen.
    assert body["seen"] is False
    assert body["warning"]
    detail = await client.get(f"/api/v1/projects/rtv-open/branches/{branch_id}")
    assert detail.json()["target_version"] == "6.21.0"


@pytest.mark.asyncio
async def test_blank_value_clears_the_target(client: AsyncClient) -> None:
    await _seed_plan(client, "rtv-clear")
    branch_id = await _create_branch(client, "rtv-clear")
    await client.put(_url("rtv-clear", branch_id), json={"target_version": "6.21.0"})

    resp = await client.put(_url("rtv-clear", branch_id), json={"target_version": "   "})

    assert resp.status_code == 200
    assert resp.json()["target_version"] is None
    assert resp.json()["seen"] is True
    detail = await client.get(f"/api/v1/projects/rtv-clear/branches/{branch_id}")
    assert detail.json()["target_version"] is None


@pytest.mark.asyncio
async def test_merged_branch_stays_editable_and_the_change_is_audited(
    client: AsyncClient,
) -> None:
    await _seed_plan(client, "rtv-merged")
    branch_id = await _create_branch(client, "rtv-merged")
    await client.put(_url("rtv-merged", branch_id), json={"target_version": "6.21.0"})
    merged = await _approve_and_merge(client, "rtv-merged", branch_id)
    assert merged.status_code == 200, merged.text

    resp = await client.put(_url("rtv-merged", branch_id), json={"target_version": "6.22.0"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["target_version"] == "6.22.0"
    async with TestSessionLocal() as session:
        rows = (
            await session.scalars(
                select(AuditLog).where(AuditLog.action == "plan_branch.set_target_version")
            )
        ).all()
    payloads = [r.payload for r in rows]
    assert len(payloads) == 2
    assert {"from": None, "to": "6.21.0", "after_merge": False} in payloads
    assert {"from": "6.21.0", "to": "6.22.0", "after_merge": True} in payloads


@pytest.mark.asyncio
async def test_saving_the_same_value_again_is_not_audited(client: AsyncClient) -> None:
    await _seed_plan(client, "rtv-same")
    branch_id = await _create_branch(client, "rtv-same")
    for _ in range(2):
        resp = await client.put(_url("rtv-same", branch_id), json={"target_version": " 6.21.0 "})
        assert resp.status_code == 200, resp.text

    async with TestSessionLocal() as session:
        rows = (
            await session.scalars(
                select(AuditLog).where(AuditLog.action == "plan_branch.set_target_version")
            )
        ).all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_closed_branch_is_refused_until_reopened(client: AsyncClient) -> None:
    await _seed_plan(client, "rtv-closed")
    branch_id = await _create_branch(client, "rtv-closed")
    await _transition(client, "rtv-closed", branch_id, "close")

    resp = await client.put(_url("rtv-closed", branch_id), json={"target_version": "6.21.0"})

    assert resp.status_code == 409
    assert "reopen" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_main_branch_has_no_target_version(client: AsyncClient) -> None:
    await _seed_plan(client, "rtv-main")

    resp = await client.put(
        _url("rtv-main", await _main_id(client, "rtv-main")), json={"target_version": "1.0"}
    )

    assert resp.status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["6.21\n.0", "x" * 501, "a\x00b"])
async def test_bad_values_are_422(client: AsyncClient, value: str) -> None:
    await _seed_plan(client, "rtv-bad")
    branch_id = await _create_branch(client, "rtv-bad")

    resp = await client.put(_url("rtv-bad", branch_id), json={"target_version": value})

    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_unknown_branch_is_404(client: AsyncClient) -> None:
    await _seed_plan(client, "rtv-404")

    resp = await client.put(
        _url("rtv-404", "00000000-0000-0000-0000-000000000000"),
        json={"target_version": "1.0"},
    )

    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_viewer_cannot_set_it(client: AsyncClient) -> None:
    await _seed_plan(client, "rtv-viewer")
    branch_id = await _create_branch(client, "rtv-viewer")

    async with _signed_in_as("viewer", client, "rtv-viewer") as (viewer, _headers):
        resp = await viewer.put(_url("rtv-viewer", branch_id), json={"target_version": "6.21.0"})

    assert resp.status_code == 403
    detail = await client.get(f"/api/v1/projects/rtv-viewer/branches/{branch_id}")
    assert detail.json()["target_version"] is None


@pytest.mark.asyncio
async def test_setting_it_leaves_approvals_fresh(client: AsyncClient) -> None:
    await _seed_plan(client, "rtv-approvals")
    branch_id = await _create_branch(client, "rtv-approvals")
    await _transition(client, "rtv-approvals", branch_id, "submit")
    await _transition(client, "rtv-approvals", branch_id, "approve")

    await client.put(_url("rtv-approvals", branch_id), json={"target_version": "6.21.0"})

    detail = await client.get(f"/api/v1/projects/rtv-approvals/branches/{branch_id}")
    body = detail.json()
    assert body["status"] == "approved"
    assert [a["stale"] for a in body["approvals"]] == [False]
