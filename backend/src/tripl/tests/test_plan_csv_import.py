"""Importing a tracking plan from a CSV file.

The preview lists what would be created, updated or skipped and every row error
with its line; the apply writes all of it or nothing; both need an editing role.
"""

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from tripl.main import app
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.organization import Organization
from tripl.models.project import Project
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.services import _plan_csv_parse
from tripl.tests._members import add_member_by_slug
from tripl.tests.conftest import TestSessionLocal

HEADER = "event,event_type,description,owner,property,property_type,required"


def _url(slug: str, *, preview: bool = False) -> str:
    base = f"/api/v1/projects/{slug}/plan/import-csv"
    return f"{base}/preview" if preview else base


async def _project(client: AsyncClient, slug: str) -> uuid.UUID:
    resp = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert resp.status_code == 201, resp.text
    return uuid.UUID(resp.json()["id"])


async def _plan_rows(project_id: uuid.UUID) -> dict[str, object]:
    async with TestSessionLocal() as session:
        types = (
            (await session.execute(select(EventType).where(EventType.project_id == project_id)))
            .scalars()
            .all()
        )
        events = (
            (await session.execute(select(Event).where(Event.project_id == project_id)))
            .scalars()
            .all()
        )
        variables = (
            (await session.execute(select(Variable).where(Variable.project_id == project_id)))
            .scalars()
            .all()
        )
        entries = (
            (
                await session.execute(
                    select(VariableEventValueOverride).where(
                        VariableEventValueOverride.project_id == project_id
                    )
                )
            )
            .scalars()
            .all()
        )
        names = {v.id: v.name for v in variables}
        event_names = {e.id: e.name for e in events}
        return {
            "types": sorted(t.name for t in types),
            "events": {e.name: (e.description, e.owner_id, e.branch_id) for e in events},
            "variables": {v.name: v.variable_type for v in variables},
            "entries": {
                (event_names[x.event_id], names[x.variable_id]): x.required for x in entries
            },
        }


@pytest.mark.asyncio
async def test_preview_lists_changes_and_apply_writes_them(client: AsyncClient) -> None:
    project_id = await _project(client, "csv-import")
    csv_text = "\n".join(
        [
            HEADER,
            "signup_completed,Screen,The account was created,test@example.com,plan_id,string,true",
            "signup_completed,Screen,,,referrer,string,false",
            "checkout_started,Action,Checkout opened,,,,",
            "checkout_started,Action,,,plan_id,,",
        ]
    )

    preview = await client.post(_url("csv-import", preview=True), json={"csv": csv_text})
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["rows"] == 4
    assert body["errors"] == []
    assert body["can_apply"] is True
    assert body["applied"] is False
    created = {(c["kind"], c["name"], c["line"]) for c in body["changes"]}
    assert ("event_type", "Screen", 2) in created
    assert ("event", "signup_completed", 2) in created
    assert ("event", "checkout_started", 4) in created
    assert ("property", "referrer", 3) in created
    assert ("event_property", "checkout_started / plan_id", 5) in created
    assert body["counts"] == {"create": 9, "update": 0, "skip": 0}
    # The preview writes nothing.
    assert (await _plan_rows(project_id))["events"] == {}

    applied = await client.post(_url("csv-import"), json={"csv": csv_text})
    assert applied.status_code == 200, applied.text
    assert applied.json()["applied"] is True
    rows = await _plan_rows(project_id)
    assert rows["types"] == ["Action", "Screen"]
    assert set(rows["events"]) == {"signup_completed", "checkout_started"}  # type: ignore[arg-type]
    signup = rows["events"]["signup_completed"]  # type: ignore[index]
    assert signup[0] == "The account was created"
    assert signup[1] is not None
    assert rows["variables"] == {"plan_id": "string", "referrer": "string"}
    assert rows["entries"] == {
        ("signup_completed", "plan_id"): True,
        ("signup_completed", "referrer"): False,
        ("checkout_started", "plan_id"): False,
    }

    # The same file again changes nothing: everything is skipped.
    again = await client.post(_url("csv-import", preview=True), json={"csv": csv_text})
    assert again.json()["counts"]["create"] == 0
    assert again.json()["counts"]["update"] == 0
    assert again.json()["can_apply"] is False

    # A second file updates a description and a required flag, and a blank
    # cell clears nothing.
    update = "\n".join(
        [
            HEADER,
            "checkout_started,action,Checkout page opened,,plan_id,,true",
            "signup_completed,Screen,,,,,",
        ]
    )
    upd = await client.post(_url("csv-import", preview=True), json={"csv": update})
    assert upd.status_code == 200, upd.text
    actions = {(c["kind"], c["name"]): (c["action"], c["detail"]) for c in upd.json()["changes"]}
    assert actions[("event_type", "Action")][0] == "skip"
    assert actions[("event", "checkout_started")] == ("update", "description")
    assert actions[("event_property", "checkout_started / plan_id")] == (
        "update",
        "now required",
    )
    assert actions[("event", "signup_completed")] == ("skip", "no changes")
    assert (await client.post(_url("csv-import"), json={"csv": update})).status_code == 200
    rows = await _plan_rows(project_id)
    assert rows["events"]["checkout_started"][0] == "Checkout page opened"  # type: ignore[index]
    assert rows["events"]["signup_completed"][0] == "The account was created"  # type: ignore[index]
    assert rows["entries"][("checkout_started", "plan_id")] is True  # type: ignore[index]


@pytest.mark.asyncio
async def test_the_import_stays_in_the_callers_organization(client: AsyncClient) -> None:
    # Another organization holds a project with the same slug, created first.
    other_org_id = uuid.uuid4()
    other_project_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(Organization(id=other_org_id, slug="other-org", name="Other org"))
        await session.flush()
        session.add(
            Project(
                id=other_project_id, name="Shared", slug="csv-shared", organization_id=other_org_id
            )
        )
        await session.commit()
    project_id = await _project(client, "csv-shared")
    csv_text = "\n".join([HEADER, "own_event,Screen,,,,,"])

    preview = await client.post(_url("csv-shared", preview=True), json={"csv": csv_text})
    assert preview.status_code == 200, preview.text
    applied = await client.post(_url("csv-shared"), json={"csv": csv_text})
    assert applied.status_code == 200, applied.text
    assert set((await _plan_rows(project_id))["events"]) == {"own_event"}  # type: ignore[arg-type]
    assert (await _plan_rows(other_project_id))["events"] == {}


@pytest.mark.asyncio
async def test_a_file_with_one_bad_row_writes_nothing(client: AsyncClient) -> None:
    project_id = await _project(client, "csv-bad")
    csv_text = "\n".join(
        [
            HEADER,
            "good_event,Screen,,,,,",
            ",Screen,,,,,",
            "other_event,Screen,,stranger@example.com,,,",
            "typed_event,Screen,,,amount,decimal,maybe",
            "x_event,Screen,,,amount,number,",
            "x_event,Screen,,,amount,string,",
            "y_event,Screen,,,Bad Name,,",
        ]
    )
    preview = await client.post(_url("csv-bad", preview=True), json={"csv": csv_text})
    assert preview.status_code == 200, preview.text
    errors = preview.json()["errors"]
    lines = [error["line"] for error in errors]
    assert lines == sorted(lines)
    by_line = {error["line"]: error["message"] for error in errors}
    assert "event name is empty" in by_line[3]
    assert "stranger@example.com" in by_line[4]
    assert any(e["line"] == 5 and "decimal" in e["message"] for e in errors)
    assert any(e["line"] == 5 and "maybe" in e["message"] for e in errors)
    assert "line 6" in by_line[7]
    assert "Bad Name" in by_line[8]
    assert preview.json()["can_apply"] is False

    applied = await client.post(_url("csv-bad"), json={"csv": csv_text})
    assert applied.status_code == 422, applied.text
    rows = await _plan_rows(project_id)
    assert rows["types"] == []
    assert rows["events"] == {}
    assert rows["variables"] == {}


@pytest.mark.asyncio
async def test_a_viewer_can_neither_preview_nor_apply(client: AsyncClient) -> None:
    project_id = await _project(client, "csv-viewer")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as viewer:
        resp = await viewer.post(
            "/api/v1/auth/register",
            json={"email": "viewer@example.com", "password": "Password123!", "name": "Viewer"},
        )
        assert resp.status_code == 201, resp.text
        await add_member_by_slug("csv-viewer", "viewer@example.com", "viewer")
        csv_text = f"{HEADER}\nsome_event,Screen,,,,,"
        for url in (_url("csv-viewer", preview=True), _url("csv-viewer")):
            denied = await viewer.post(url, json={"csv": csv_text})
            assert denied.status_code == 403, denied.text
    assert (await _plan_rows(project_id))["events"] == {}


@pytest.mark.asyncio
async def test_size_row_and_header_limits_refuse_the_file(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _project(client, "csv-limits")
    monkeypatch.setattr(_plan_csv_parse, "MAX_CSV_BYTES", 200)
    big = HEADER + "\n" + "\n".join(f"event_{i},Screen,,,,," for i in range(20))
    resp = await client.post(_url("csv-limits", preview=True), json={"csv": big})
    assert resp.status_code == 413, resp.text

    monkeypatch.setattr(_plan_csv_parse, "MAX_CSV_BYTES", 2 * 1024 * 1024)
    monkeypatch.setattr(_plan_csv_parse, "MAX_CSV_ROWS", 3)
    many = HEADER + "\n" + "\n".join(f"event_{i},Screen,,,,," for i in range(4))
    resp = await client.post(_url("csv-limits", preview=True), json={"csv": many})
    assert resp.status_code == 422, resp.text
    assert "more than 3 rows" in resp.json()["detail"]

    resp = await client.post(
        _url("csv-limits", preview=True), json={"csv": "event,colour\nsome_event,red"}
    )
    assert resp.status_code == 422, resp.text
    assert "event_type" in resp.json()["detail"]
    assert "colour" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_semicolons_a_byte_order_mark_and_header_aliases_are_read(
    client: AsyncClient,
) -> None:
    await _project(client, "csv-dialect")
    csv_text = "﻿Event Name;Type;Property Name;Required\r\nopened_app;Screen;os;yes\r\n"
    resp = await client.post(_url("csv-dialect", preview=True), json={"csv": csv_text})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["errors"] == []
    names = {(c["kind"], c["name"], c["detail"]) for c in body["changes"]}
    assert ("event", "opened_app", "") in names
    assert ("event_property", "opened_app / os", "required") in names


def test_a_row_with_a_multiline_cell_is_reported_at_its_first_line() -> None:
    csv_text = (
        "event,event_type,description,property_type\n"
        'a_event,Screen,"line one\nline two\nline three",bogus\n'
        "b_event,Screen,,bogus\n"
    )
    parsed = _plan_csv_parse.parse_plan_csv(csv_text)
    assert sorted({problem.line for problem in parsed.problems}) == [2, 5]


@pytest.mark.asyncio
async def test_a_type_with_required_fields_refuses_new_events(client: AsyncClient) -> None:
    project_id = await _project(client, "csv-fields")
    et = await client.post(
        "/api/v1/projects/csv-fields/event-types",
        json={"name": "track", "display_name": "Track"},
    )
    assert et.status_code == 201, et.text
    field = await client.post(
        f"/api/v1/projects/csv-fields/event-types/{et.json()['id']}/fields",
        json={
            "name": "screen",
            "display_name": "Screen",
            "field_type": "string",
            "is_required": True,
        },
    )
    assert field.status_code == 201, field.text
    resp = await client.post(
        _url("csv-fields", preview=True), json={"csv": f"{HEADER}\nnew_event,Track,,,,,"}
    )
    assert resp.status_code == 200, resp.text
    [error] = resp.json()["errors"]
    assert error["line"] == 2
    assert "screen" in error["message"]
    assert (
        await client.post(_url("csv-fields"), json={"csv": f"{HEADER}\nnew_event,Track,,,,,"})
    ).status_code == 422
    assert (await _plan_rows(project_id))["events"] == {}


@pytest.mark.asyncio
async def test_branch_import_leaves_main_alone(client: AsyncClient) -> None:
    project_id = await _project(client, "csv-branch")
    branch = await client.post("/api/v1/projects/csv-branch/branches", json={"name": "feature"})
    assert branch.status_code == 201, branch.text
    branch_id = branch.json()["id"]
    csv_text = f"{HEADER}\nbranch_event,Screen,On the branch,,,,"
    resp = await client.post(
        _url("csv-branch"), params={"branch": branch_id}, json={"csv": csv_text}
    )
    assert resp.status_code == 200, resp.text
    rows = await _plan_rows(project_id)
    assert rows["events"]["branch_event"][2] == uuid.UUID(branch_id)  # type: ignore[index]
    main = await client.get("/api/v1/projects/csv-branch/events")
    assert all(item["name"] != "branch_event" for item in main.json()["items"])


@pytest.mark.asyncio
async def test_a_new_property_may_not_take_another_propertys_token(client: AsyncClient) -> None:
    """A name another property claims as its scan identity or a binding is refused,
    as creating it in the app is: the scan would hand that token to whichever
    property sorts first."""
    project_id = await _project(client, "csv-token")
    renamed = await client.post(
        "/api/v1/projects/csv-token/properties", json={"name": "page_identifier"}
    )
    assert renamed.status_code == 201, renamed.text
    # A scan-minted property renamed in the app keeps its scan identity.
    async with TestSessionLocal() as session:
        variable = await session.get(Variable, uuid.UUID(renamed.json()["id"]))
        assert variable is not None
        variable.source_name = "page_id"
        await session.commit()
    bound = await client.post(
        "/api/v1/projects/csv-token/properties",
        json={"name": "zz_ref", "bindings": ["page_ref"]},
    )
    assert bound.status_code == 201, bound.text

    csv_text = "\n".join(
        [
            HEADER,
            "opened,Screen,,,page_id,string,false",
            "opened,Screen,,,page_ref,string,false",
        ]
    )
    preview = await client.post(_url("csv-token", preview=True), json={"csv": csv_text})
    assert preview.status_code == 200, preview.text
    by_line = {error["line"]: error["message"] for error in preview.json()["errors"]}
    assert "page_identifier" in by_line[2]
    assert "zz_ref" in by_line[3]
    assert preview.json()["can_apply"] is False

    applied = await client.post(_url("csv-token"), json={"csv": csv_text})
    assert applied.status_code == 422, applied.text
    rows = await _plan_rows(project_id)
    assert set(rows["variables"]) == {"page_identifier", "zz_ref"}  # type: ignore[arg-type]
