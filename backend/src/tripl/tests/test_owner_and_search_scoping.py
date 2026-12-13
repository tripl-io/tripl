"""An event owner must belong to the project; list search terms are literal text.

Also the data-source catalog: an account with no membership of the organization
reads nothing from it.
"""

import uuid
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from tripl.main import app
from tripl.models.organization import OrganizationMember
from tripl.tests._members import add_member_by_slug
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_metrics_api import _seed_event_metrics_at

PASSWORD = "Password123!"


async def _register_second_user(email: str) -> tuple[AsyncClient, str]:
    """A signed-in second account (own client) and its user id."""
    other = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    resp = await other.post(
        "/api/v1/auth/register", json={"email": email, "password": PASSWORD, "name": email}
    )
    assert resp.status_code == 201, resp.text
    me = await other.get("/api/v1/auth/me")
    assert me.status_code == 200, me.text
    return other, me.json()["id"]


async def _project_with_event(client: AsyncClient, slug: str) -> tuple[str, str]:
    """A project with one event type and one event; returns (event_type_id, event_id)."""
    created = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert created.status_code == 201, created.text
    et = await client.post(
        f"/api/v1/projects/{slug}/event-types", json={"name": "pv", "display_name": "Page View"}
    )
    assert et.status_code == 201, et.text
    event = await client.post(
        f"/api/v1/projects/{slug}/events", json={"event_type_id": et.json()["id"], "name": "seed"}
    )
    assert event.status_code == 201, event.text
    return et.json()["id"], event.json()["id"]


@pytest.mark.asyncio
async def test_event_owner_must_be_a_project_member(client: AsyncClient):
    slug = "own-scope-events"
    et_id, event_id = await _project_with_event(client, slug)
    stranger_client, stranger_id = await _register_second_user("own-scope-stranger@example.com")
    try:
        me = (await client.get("/api/v1/auth/me")).json()["id"]
        base = f"/api/v1/projects/{slug}/events"

        # Neither an unknown id nor a real user outside the project is accepted, and the
        # answer is the same for both.
        for outsider in (str(uuid.uuid4()), stranger_id):
            created = await client.post(
                base, json={"event_type_id": et_id, "name": "x", "owner_id": outsider}
            )
            assert created.status_code == 422, created.text
            patched = await client.patch(f"{base}/{event_id}", json={"owner_id": outsider})
            assert patched.status_code == 422, patched.text
            bulk_updated = await client.post(
                f"{base}/bulk-update", json={"event_ids": [event_id], "owner_id": outsider}
            )
            assert bulk_updated.status_code == 422, bulk_updated.text
            bulk_created = await client.post(
                f"{base}/bulk",
                json=[
                    {"event_type_id": et_id, "name": "fine"},
                    {"event_type_id": et_id, "name": "bad", "owner_id": outsider},
                ],
            )
            assert bulk_created.status_code == 422, bulk_created.text

        # Nothing was stored by the refused calls.
        listed = await client.get(base)
        assert [item["name"] for item in listed.json()["items"]] == ["seed"]
        assert listed.json()["items"][0]["owner_id"] is None

        # A member passes, and null still clears the owner.
        assigned = await client.patch(f"{base}/{event_id}", json={"owner_id": me})
        assert assigned.status_code == 200, assigned.text
        assert assigned.json()["owner_id"] == me
        await add_member_by_slug(slug, "own-scope-stranger@example.com", "viewer")
        handed_over = await client.patch(f"{base}/{event_id}", json={"owner_id": stranger_id})
        assert handed_over.status_code == 200, handed_over.text
        cleared = await client.patch(f"{base}/{event_id}", json={"owner_id": None})
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["owner_id"] is None
        bulk_cleared = await client.post(
            f"{base}/bulk-update", json={"event_ids": [event_id], "owner_id": None}
        )
        assert bulk_cleared.status_code == 204, bulk_cleared.text
    finally:
        await stranger_client.aclose()


@pytest.mark.asyncio
async def test_events_metrics_search_treats_wildcards_as_text(client: AsyncClient):
    slug = "own-scope-metrics-search"
    et_id, _ = await _project_with_event(client, slug)
    project_id = (await client.get(f"/api/v1/projects/{slug}")).json()["id"]
    bucket = datetime(2026, 9, 1, 10, tzinfo=UTC)
    for name, count in (("a_b", 4), ("axb", 9)):
        created = await client.post(
            f"/api/v1/projects/{slug}/events", json={"event_type_id": et_id, "name": name}
        )
        assert created.status_code == 201, created.text
        await _seed_event_metrics_at(
            project_id, created.json()["id"], name=f"scan {name}", points=[(bucket, count)]
        )

    resp = await client.get(f"/api/v1/projects/{slug}/events-metrics", params={"search": "a_b"})
    assert resp.status_code == 200, resp.text
    assert [point["count"] for point in resp.json()["data"]] == [4]
    resp = await client.get(f"/api/v1/projects/{slug}/events-metrics", params={"search": "%"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"] == []


@pytest.mark.asyncio
async def test_fact_table_search_treats_wildcards_as_text(client: AsyncClient):
    slug = "own-scope-fact-search"
    created = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert created.status_code == 201, created.text
    for name in ("orders_paid", "ordersxpaid"):
        resp = await client.post(
            f"/api/v1/projects/{slug}/fact-tables",
            json={
                "name": name,
                "display_name": name,
                "sql": "SELECT id, user_id, amount, created_at FROM orders",
                "timestamp_column": "created_at",
                "columns": [
                    {"name": "amount", "type": "number"},
                    {"name": "user_id", "type": "string"},
                ],
                "identifier_columns": ["user_id"],
            },
        )
        assert resp.status_code == 201, resp.text

    resp = await client.get(f"/api/v1/projects/{slug}/fact-tables", params={"search": "s_p"})
    assert resp.status_code == 200, resp.text
    assert [row["name"] for row in resp.json()["items"]] == ["orders_paid"]
    resp = await client.get(f"/api/v1/projects/{slug}/fact-tables", params={"search": "%"})
    assert resp.json()["items"] == []


@pytest.mark.asyncio
async def test_data_source_catalog_needs_org_membership(client: AsyncClient):
    created = await client.post(
        "/api/v1/data-sources",
        json={
            "name": "scope-ch",
            "db_type": "clickhouse",
            "host": "localhost",
            "port": 8123,
            "database_name": "db",
        },
    )
    assert created.status_code == 201, created.text
    source_id = created.json()["id"]

    outsider, outsider_id = await _register_second_user("ds-outsider@example.com")
    try:
        async with TestSessionLocal() as session:
            await session.execute(
                delete(OrganizationMember).where(
                    OrganizationMember.user_id == uuid.UUID(outsider_id)
                )
            )
            await session.commit()

        assert (await outsider.get("/api/v1/data-sources")).status_code == 403
        assert (await outsider.get(f"/api/v1/data-sources/{source_id}")).status_code == 403
        # A member still reads it.
        assert (await client.get("/api/v1/data-sources")).status_code == 200
        assert (await client.get(f"/api/v1/data-sources/{source_id}")).status_code == 200
    finally:
        await outsider.aclose()


@pytest.mark.asyncio
async def test_csv_import_owner_must_be_a_project_member(client: AsyncClient):
    slug = "own-scope-csv"
    await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    email = "own-scope-csv-nomember@example.com"
    other, _ = await _register_second_user(email)
    try:
        # An organization member whose project row opts them out of this project.
        await add_member_by_slug(slug, email, "none")
        header = "event,event_type,description,owner,property,property_type,required"
        csv_text = f"{header}\nsignup,Screen,,{email},,,"
        url = f"/api/v1/projects/{slug}/plan/import-csv"
        preview = await client.post(f"{url}/preview", json={"csv": csv_text})
        assert preview.status_code == 200, preview.text
        assert preview.json()["can_apply"] is False
        assert email in preview.json()["errors"][0]["message"]
        applied = await client.post(url, json={"csv": csv_text})
        assert applied.status_code == 422, applied.text

        await add_member_by_slug(slug, email, "viewer")
        applied = await client.post(url, json={"csv": csv_text})
        assert applied.status_code == 200, applied.text
    finally:
        await other.aclose()


@pytest.mark.asyncio
async def test_events_list_search_treats_wildcards_as_text(client: AsyncClient):
    slug = "own-scope-list-search"
    et_id, _ = await _project_with_event(client, slug)
    for name in ("a_b", "axb"):
        created = await client.post(
            f"/api/v1/projects/{slug}/events", json={"event_type_id": et_id, "name": name}
        )
        assert created.status_code == 201, created.text
    base = f"/api/v1/projects/{slug}/events"
    listed = await client.get(base, params={"search": "a_b"})
    assert [item["name"] for item in listed.json()["items"]] == ["a_b"]
    listed = await client.get(base, params={"search": "%"})
    assert listed.json()["items"] == []
