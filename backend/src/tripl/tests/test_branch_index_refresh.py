"""Every plan write refreshes the branch's search index through one public call."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient

from tripl.services.search import search_service
from tripl.tests.conftest import TestSessionLocal


@pytest.mark.asyncio
async def test_every_event_write_applies_the_demo_vectors(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A demo row rebuilt by a write keeps its precomputed vectors, whatever the write."""
    project = "/api/v1/projects/demo-vectors"

    async def call(method: str, path: str, body: object = None) -> Any:
        resp = await client.request(method, path, json=body)
        assert resp.is_success, resp.text
        return resp.json() if resp.content else None

    await call("POST", "/api/v1/projects", {"name": "Demo vectors", "slug": "demo-vectors"})
    event_type = await call("POST", f"{project}/event-types", {"name": "t", "display_name": "T"})

    def item(name: str) -> dict[str, object]:
        return {"event_type_id": event_type["id"], "name": name, "field_values": []}

    stamped: list[uuid.UUID] = []

    async def stamp(_session: object, *, branch_id: uuid.UUID, **_kwargs: object) -> int:
        stamped.append(branch_id)
        return 0

    monkeypatch.setattr(search_service, "_apply_demo_search_embeddings", stamp)

    async def write(method: str, path: str, body: object = None) -> Any:
        stamped.clear()
        answer = await call(method, f"{project}{path}", body)
        assert len(stamped) == 1, (method, path)
        return answer

    first = (await write("POST", "/events", item("one")))["id"]
    rest = [row["id"] for row in await write("POST", "/events/bulk", [item("two"), item("three")])]
    await write("PATCH", f"/events/{first}", {"description": "edited"})
    await write("POST", "/events/bulk-update", {"event_ids": rest, "status": "in_review"})
    await write("DELETE", f"/events/{first}")
    await write("POST", "/events/bulk-delete", {"event_ids": rest})
    await write("POST", "/plan/import-csv", {"csv": "event_type,event\nt,imported\n"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("worker_runs", "enqueue_works", "rebuild_works", "asked", "rebuilt"),
    [
        (True, True, True, 1, 0),
        (True, False, True, 1, 1),
        (False, True, True, 0, 1),
        (True, False, False, 1, 1),
        (False, True, False, 0, 1),
    ],
)
async def test_a_committed_branch_is_queued_or_rebuilt_and_never_raises(
    monkeypatch: pytest.MonkeyPatch,
    worker_runs: bool,
    enqueue_works: bool,
    rebuild_works: bool,
    asked: int,
    rebuilt: int,
) -> None:
    queued: list[uuid.UUID] = []
    inline: list[tuple[object, uuid.UUID]] = []

    async def queue(_project_id: uuid.UUID, branch_id: uuid.UUID) -> bool:
        queued.append(branch_id)
        return enqueue_works

    async def rebuild(session: object, *, branch_id: uuid.UUID, **_kwargs: object) -> None:
        inline.append((session, branch_id))
        if not rebuild_works:
            raise RuntimeError("index broken")

    monkeypatch.setattr(search_service, "_is_postgres", lambda _session: worker_runs)
    monkeypatch.setattr(search_service, "_queue_branch_reindex", queue)
    monkeypatch.setattr(search_service, "reindex_project_branch", rebuild)
    branch_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        await search_service.refresh_committed_branch(
            session, project_id=uuid.uuid4(), branch_id=branch_id, slug="p"
        )
        assert queued == [branch_id] * asked
        assert [branch for _session, branch in inline] == [branch_id] * rebuilt
        # A failed rebuild must not leave the caller's session awaiting a rollback.
        assert all(used is not session for used, _branch in inline)
