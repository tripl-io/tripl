"""Every event write goes through one create path and one commit epilogue."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import event as sa_event

from tripl import cache
from tripl.services.search import search_service
from tripl.tests._event_seed import _seed_scan_name_rule
from tripl.tests.conftest import engine

EVENTS = "/api/v1/projects/{slug}/events"


@contextmanager
def _recorded_event_inserts() -> Iterator[list[str]]:
    inserts: list[str] = []

    def _record(_c: Any, _cur: Any, statement: str, *_rest: Any) -> None:
        if statement.lstrip().upper().startswith("INSERT INTO EVENTS "):
            inserts.append(statement)

    sa_event.listen(engine.sync_engine, "before_cursor_execute", _record)
    try:
        yield inserts
    finally:
        sa_event.remove(engine.sync_engine, "before_cursor_execute", _record)


async def _post(client: AsyncClient, url: str, body: object) -> Any:
    resp = await client.post(url, json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _seed(client: AsyncClient, slug: str) -> dict[str, str]:
    """A type ruled by ``{action}`` that holds ``taken``, and one meta field."""
    project = f"/api/v1/projects/{slug}"
    await _post(client, "/api/v1/projects", {"name": slug, "slug": slug})
    type_id = (await _post(client, f"{project}/event-types", {"name": "t", "display_name": "T"}))[
        "id"
    ]
    fields = f"{project}/event-types/{type_id}/fields"
    ids = {"type": type_id}
    for name, kind, required in (
        ("action", "string", True),
        ("label", "string", False),
        ("payload", "json", False),
    ):
        ids[name] = (
            await _post(
                client,
                fields,
                {"name": name, "display_name": name, "field_type": kind, "is_required": required},
            )
        )["id"]
    ids["meta"] = (
        await _post(
            client,
            f"{project}/meta-fields",
            {"name": "jira", "display_name": "Jira", "field_type": "string"},
        )
    )["id"]
    await _seed_scan_name_rule(slug, type_id, "{action}")
    await _post(client, f"{project}/events", _item(ids, "taken"))
    return ids


def _item(ids: dict[str, str], action: str | None, **extra: object) -> dict[str, Any]:
    values = [] if action is None else [{"field_definition_id": ids["action"], "value": action}]
    return {"event_type_id": ids["type"], "name": "typed", "field_values": values, **extra}


def _refused_payloads(ids: dict[str, str]) -> dict[str, dict[str, Any]]:
    action = {"field_definition_id": ids["action"], "value": "fresh"}
    meta = {"meta_field_definition_id": ids["meta"], "value": "A-1"}
    unknown = str(uuid.UUID(int=7))
    return {
        "event type": {**_item(ids, "fresh"), "event_type_id": unknown},
        "required field": _item(ids, None),
        "unknown field": _item(
            ids, None, field_values=[action, {"field_definition_id": unknown, "value": "x"}]
        ),
        "repeated field": _item(ids, None, field_values=[action, action]),
        "bad json": _item(
            ids, None, field_values=[action, {"field_definition_id": ids["payload"], "value": "{"}]
        ),
        "unnamed by the rule": _item(ids, ""),
        "held identity": _item(ids, "taken"),
        "unknown meta": _item(
            ids, "fresh", meta_values=[{"meta_field_definition_id": unknown, "value": "x"}]
        ),
        "second meta value": _item(ids, "fresh", meta_values=[meta, {**meta, "value": "A-2"}]),
    }


@pytest.mark.asyncio
async def test_single_and_bulk_create_refuse_the_same_payloads_before_writing(
    client: AsyncClient,
) -> None:
    slug = "ev-one-create-path"
    ids = await _seed(client, slug)
    url = EVENTS.format(slug=slug)
    for reason, payload in _refused_payloads(ids).items():
        with _recorded_event_inserts() as inserts:
            single = await client.post(url, json=payload)
            bulk = await client.post(f"{url}/bulk", json=[_item(ids, "other"), payload])
        assert single.status_code in {409, 422}, f"{reason}: {single.text}"
        assert bulk.status_code == single.status_code, f"{reason}: {bulk.text}"
        assert bulk.json()["detail"] == f"Event 2 of 2: {single.json()['detail']}", reason
        assert inserts == [], reason


@pytest.mark.asyncio
async def test_single_and_bulk_create_store_the_same_row(client: AsyncClient) -> None:
    slug = "ev-one-create-row"
    ids = await _seed(client, slug)
    url = EVENTS.format(slug=slug)

    def payload(action: str) -> dict[str, Any]:
        return _item(
            ids,
            action,
            title=" Title ",
            description="why",
            status="in_review",
            reviewed=True,
            tags=["a"],
            meta_values=[{"meta_field_definition_id": ids["meta"], "value": "A-1"}],
        )

    single = await _post(client, url, payload("one"))
    [bulk] = await _post(client, f"{url}/bulk", [payload("two")])
    for row, action in ((single, "one"), (bulk, "two")):
        assert row["name"] == row["source_name"] == action
        assert row["field_values"][0]["value"] == action
    for column in ("title", "description", "status", "reviewed", "owner_id"):
        assert single[column] == bulk[column], column
    assert [t["name"] for t in single["tags"]] == [t["name"] for t in bulk["tags"]] == ["a"]
    assert single["meta_values"][0]["value"] == bulk["meta_values"][0]["value"] == "A-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("on_branch", [False, True])
async def test_every_event_write_reindexes_and_enqueues_in_its_commit(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, on_branch: bool
) -> None:
    slug = f"ev-epilogue-{int(on_branch)}"
    ids = await _seed(client, slug)
    url, query = EVENTS.format(slug=slug), ""
    if on_branch:
        branch = await _post(client, f"/api/v1/projects/{slug}/branches", {"name": "b"})
        query = f"?branch={branch['id']}"
        types = await client.get(f"/api/v1/projects/{slug}/event-types{query}")
        [event_type] = types.json()
        ids = {"type": event_type["id"]} | {
            field["name"]: field["id"] for field in event_type["field_definitions"]
        }

    steps: list[str] = []
    reindex, enqueue, bust = (
        search_service._reindex_branch_documents,
        search_service._queue_embedding_refresh,
        cache.delete_prefix,
    )

    async def _reindex(*args: Any, **kwargs: Any) -> Any:
        steps.append("reindex")
        return await reindex(*args, **kwargs)

    async def _enqueue(*args: Any, **kwargs: Any) -> Any:
        steps.append("enqueue")
        return await enqueue(*args, **kwargs)

    async def _bust(prefix: str) -> Any:
        if prefix == cache.prefix_projects():
            steps.append("bust")
        return await bust(prefix)

    def _commit(_connection: Any) -> None:
        steps.append("commit")

    monkeypatch.setattr(search_service, "_reindex_branch_documents", _reindex)
    monkeypatch.setattr(search_service, "_queue_embedding_refresh", _enqueue)
    monkeypatch.setattr(cache, "delete_prefix", _bust)

    async def write(method: str, path: str, body: object = None) -> Any:
        steps.clear()
        sa_event.listen(engine.sync_engine, "commit", _commit)
        try:
            resp = await client.request(method, f"{url}{path}{query}", json=body)
        finally:
            sa_event.remove(engine.sync_engine, "commit", _commit)
        assert resp.is_success, resp.text
        assert "reindex" in steps, (method, path)
        done = steps[steps.index("reindex") :]
        assert done[:3] == ["reindex", "enqueue", "commit"], (method, path, steps)
        assert ("bust" in done) is not on_branch, (method, path, steps)
        return resp.json() if resp.content else None

    first = (await write("POST", "", _item(ids, "one")))["id"]
    rest = [
        row["id"] for row in await write("POST", "/bulk", [_item(ids, "two"), _item(ids, "three")])
    ]
    await write("PATCH", f"/{first}", {"description": "edited"})
    await write("POST", "/bulk-update", {"event_ids": rest, "status": "in_review"})
    await write("DELETE", f"/{first}")
    await write("POST", "/bulk-delete", {"event_ids": rest})
