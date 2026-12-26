"""A docs import that loses a race to another writer answers 409 from any of its writes."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.exc import IntegrityError

from tripl.services.docs import docs_bundle, docs_bundle_translations, docs_folders
from tripl.services.docs import docs_store as store
from tripl.tests._docs_helpers import create_project, get_doc, put_doc


@pytest.mark.parametrize(
    ("module", "write"),
    [
        (store, "apply_content"),
        (docs_folders, "drop_orphan_folder_settings"),
        (docs_bundle_translations, "apply"),
        (docs_bundle.audit_service, "record"),
        (store, "reindex_after_write"),
    ],
)
async def test_a_lost_race_is_a_409_and_writes_nothing(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, module: Any, write: str
) -> None:
    slug = f"import-race-{write.replace('_', '-')}"
    await create_project(client, slug)
    await put_doc(client, slug, "a.md", "old")

    async def _collide(*_args: Any, **_kwargs: Any) -> None:
        raise IntegrityError("INSERT INTO doc_revisions", {}, Exception("duplicate key"))

    with monkeypatch.context() as patched:
        patched.setattr(module, write, _collide)
        resp = await client.post(
            f"/api/v1/projects/{slug}/docs/import",
            params={"scope": "project"},
            json={"files": [{"path": "a.md", "content": "new"}]},
        )

    assert resp.status_code == 409, resp.text
    assert (await get_doc(client, slug, "a.md"))["content"] == "old"
